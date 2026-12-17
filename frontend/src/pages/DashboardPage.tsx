import { useNavigate } from "react-router-dom"
import { useState, useEffect, useCallback } from "react"
import { api, Job, Tape } from "../lib/api"
import { getErrorMessage } from "../lib/errors"
import RestoreWizard from "@/components/RestoreWizard"
import ConfirmationModal from "@/components/ui/ConfirmationModal"
import PromptModal from "@/components/ui/PromptModal"
import {
    CassetteTape,
    Database,
    Activity,
    HardDrive,
    Cpu,
    MemoryStick,
    Grid,
    Server,
    ShieldCheck,
    AlertTriangle,
    Ban
} from "lucide-react"

import { useDemoMode } from "@/lib/demoModeData"
import { ThroughputWidget } from "@/components/ThroughputWidget"
import { ContextPanel } from "@/components/ContextPanel"
import { useSocket } from "@/contexts/socketStore"
import { useToast } from "@/contexts/toastStore"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"
import { StagingHealthWidget } from "@/components/StagingHealthWidget"
import { formatJobTypeLabel, formatLocalTimestamp, formatStorageBytes, getDisplayTimeZone, isActiveJobStatus } from "@/lib/format"
import { isCleaningTape, isPlaceholderTape } from "@/lib/media"


interface DriveInfo {
    id: string | number;
    type: string;
    status: 'idle' | 'busy' | 'error' | 'offline' | 'reading' | 'writing';
    current_tape?: string;
    cleaning_needed?: boolean;
}

interface SystemStats {
    cache_disk_percent: number;
    cpu_percent: number;
    ram_percent: number;
    total_capacity_bytes: number;
    used_capacity_bytes: number;
    tapes_online: number;
    total_slots: number;
    mailslot_enabled: boolean;
}

// Helper to get bar color based on usage percentage
const getResourceBarColor = (percent: number, isLive = true): string => {
    if (!isLive) return 'bg-white/5';
    if (percent === 0) return 'bg-[#27272a]';
    if (percent < 70) return 'bg-primary'; // Green - good
    if (percent < 85) return 'bg-warning'; // Yellow - warning
    return 'bg-destructive'; // Red - critical
};

// Helper to get icon color based on usage percentage
const getResourceIconColor = (percent: number, isLive = true): string => {
    if (!isLive) return 'text-[#3f3f46]';
    if (percent === 0) return 'text-[#3f3f46]';
    if (percent < 70) return 'text-primary'; // Green - good
    if (percent < 85) return 'text-warning'; // Yellow - warning
    return 'text-destructive'; // Red - critical
};

interface DrivePredictiveSummary {
    score?: number
    status?: string
    alert_stats?: {
        total?: number
        critical?: number
        warning?: number
    }
}

export default function DashboardPage() {
    const navigate = useNavigate();
    const { showToast } = useToast();

    const { isDemoMode, mockStats, mockDrives, mockJobs, mockTapes } = useDemoMode();

    // STRICT MODE: Initialize with null/empty when NOT in demo mode
    const [stats, setStats] = useState<SystemStats | null>(isDemoMode ? mockStats : null);
    const [drives, setDrives] = useState<DriveInfo[]>(isDemoMode ? mockDrives : []);
    const [jobs, setJobs] = useState<Job[]>(isDemoMode ? mockJobs : []);
    const [driveHealth, setDriveHealth] = useState<Record<string, DrivePredictiveSummary>>({});
    const [activeJob, setActiveJob] = useState<Job | null>(isDemoMode ? mockJobs.find((j: Job) => j.status === 'running') || null : null);
    const [tapes, setTapes] = useState<Tape[]>(isDemoMode ? mockTapes : []);
    const [selectedBarcodes, setSelectedBarcodes] = useState<string[]>([]);
    const [lastClickedBarcode, setLastClickedBarcode] = useState<string | null>(null);
    const [loading, setLoading] = useState(!isDemoMode);
    const [isLive, setIsLive] = useState(isDemoMode);

    const [showRestoreWizard, setShowRestoreWizard] = useState(false);
    const [errors, setErrors] = useState<string[]>([]);

    // Modal state
    const [confirmModal, setConfirmModal] = useState<{
        isOpen: boolean;
        title: string;
        message: string;
        onConfirm: () => void;
        variant: 'danger' | 'info' | 'warning';
    }>({
        isOpen: false,
        title: '',
        message: '',
        onConfirm: () => { },
        variant: 'info'
    });

    const [promptModal, setPromptModal] = useState<{
        isOpen: boolean;
        title: string;
        message: string;
        placeholder: string;
        onConfirm: (value: string) => void;
        variant: 'danger' | 'info';
    }>({
        isOpen: false,
        title: '',
        message: '',
        placeholder: '',
        onConfirm: () => { },
        variant: 'info'
    });

    const [eraseModal, setEraseModal] = useState<{
        isOpen: boolean;
        barcode: string;
        drive: number;
        mode: 'quick' | 'format' | 'secure';
        isBulk: boolean;
        barcodes: string[];
    }>({
        isOpen: false, barcode: '', drive: 0, mode: 'quick', isBulk: false, barcodes: []
    });

    const [submittingErase, setSubmittingErase] = useState(false);

    const [draggingTape, setDraggingTape] = useState<Tape | null>(null);

    const handleDragStart = (tape: Tape) => {
        setDraggingTape(tape);
    };

    const handleTapeMove = async (barcode: string, destType: 'slot' | 'drive', destValue: number) => {
        const sourceTape = tapes.find(t => t.barcode === barcode);
        if (!sourceTape) return;

        const sourceLoc = sourceTape.location_type === 'drive'
            ? `Drive ${sourceTape.drive_id}`
            : `Slot ${String(sourceTape.slot_number || 0).padStart(3, '0')}`;

        const destLoc = destType === 'drive'
            ? `Drive ${destValue}`
            : `Slot ${String(destValue).padStart(3, '0')}`;

        setConfirmModal({
            isOpen: true,
            title: 'Confirm Physical Tape Move',
            message: `Move tape ${barcode} from ${sourceLoc} to ${destLoc}? This will trigger a physical move in the library changer.`,
            variant: 'info',
            onConfirm: async () => {
                if (isDemoMode) {
                    // Update local state for demo
                    if (destType === 'slot') {
                        const updatedTapes = tapes.map(t => t.barcode === barcode ? { ...t, slot_number: destValue, location_type: 'slot' as const } : t);
                        setTapes(updatedTapes);
                    } else {
                        // Simulate move to drive for demo
                        const updatedDrives = [...drives];
                        updatedDrives[destValue] = { ...updatedDrives[destValue], current_tape: barcode, status: 'idle' };
                        setDrives(updatedDrives);
                        const updatedTapes = tapes.map(t => t.barcode === barcode ? { ...t, location_type: 'drive' as const, slot_number: destValue } : t);
                        setTapes(updatedTapes);
                    }
                    return;
                }

                try {
                    const res = await api.post('/api/tape/move', {
                        source: {
                            type: sourceTape.location_type || 'slot',
                            value: sourceTape.slot_number || 0
                        },
                        destination: {
                            type: destType,
                            value: destValue
                        }
                    });

                    if (res.success) {
                        // Refresh dashboard data
                        const fetchRes = await api.getTapes();
                        if (fetchRes.success && fetchRes.data) setTapes((fetchRes.data.tapes || []).filter((t) => !isPlaceholderTape(t)));
                    } else {
                        showToast(`Move failed: ${res.error}`, 'error');
                    }
                } catch (e) {
                    console.error('Failed to move tape:', e);
                }
            }
        });
    };

    const fetchDashboardData = useCallback(async (silent = false) => {
        // In demo mode, use mock data and skip API calls
        if (isDemoMode) {
            setStats(mockStats);
            setDrives(mockDrives);
            setJobs(mockJobs);
            setTapes(mockTapes);
            setActiveJob(mockJobs.find((j: Job) => isActiveJobStatus(j.status)) || null);
            setLoading(false);
            setIsLive(true);
            return;
        }

        if (!silent) {
            setLoading(true);
        }
        const newErrors: string[] = [];
        let telemetrySuccess = false;
        let currentTapes: Tape[] = [];
        let hasCapacity = false;

        // Fetch jobs
        const jobsRes = await api.getJobs(10);
        if (jobsRes.success && jobsRes.data) {
            setJobs(jobsRes.data.jobs);
            setActiveJob(jobsRes.data.jobs.find(j => isActiveJobStatus(j.status)) || null);
            telemetrySuccess = true;
        } else {
            newErrors.push('Failed to load jobs');
        }

        // Fetch tapes (exclude empty drive placeholders)
        const tapesRes = await api.getTapes();
        if (tapesRes.success && tapesRes.data) {
            currentTapes = (tapesRes.data.tapes || []).filter((t) => !isPlaceholderTape(t));
            setTapes(currentTapes);
            telemetrySuccess = true;
        } else {
            newErrors.push('Failed to load tapes');
        }

        // Fetch drive health
        const drivesRes = await api.getDriveHealth();
        if (drivesRes.success && drivesRes.data?.drives) {
            setDrives(drivesRes.data.drives.map(d => ({
                id: d.id,
                type: d.type,
                status: d.status as DriveInfo['status'],
                current_tape: d.current_tape,
                cleaning_needed: Boolean(d.cleaning_needed),
            })));
            telemetrySuccess = true;
        } else {
            newErrors.push('Failed to load drive status');
        }

        // Fetch predictive drive health (30-day TapeAlerts telemetry)
        const healthRes = await api.getPredictiveDriveHealth();
        if (healthRes.success && healthRes.data) {
            const rawResp = healthRes.data as unknown as { data?: Record<string, DrivePredictiveSummary> } | Record<string, DrivePredictiveSummary>;
            const rawHealth = ('data' in rawResp && rawResp.data ? rawResp.data : rawResp) as Record<string, DrivePredictiveSummary>;
            setDriveHealth(rawHealth);
        }

        // Fetch system stats
        const statsRes = await api.getSystemStats();
        if (statsRes.success && statsRes.data) {
            const apiData = statsRes.data as unknown as {
                total_capacity_bytes?: number;
                cache_disk_percent?: number;
                disk_percent?: number;
                cpu_percent?: number;
                ram_percent?: number;
                memory_percent?: number;
                used_capacity_bytes?: number;
                tapes_online?: number;
                total_slots?: number;
                mailslot_enabled?: boolean;
            };
            const totalCap = apiData.total_capacity_bytes ?? 0;
            hasCapacity = totalCap > 0;

            setStats({
                cache_disk_percent: apiData.cache_disk_percent ?? apiData.disk_percent ?? 0,
                cpu_percent: apiData.cpu_percent ?? 0,
                ram_percent: apiData.ram_percent ?? apiData.memory_percent ?? 0,
                total_capacity_bytes: totalCap,
                used_capacity_bytes: apiData.used_capacity_bytes ?? 0,
                tapes_online: apiData.tapes_online ?? 0,
                total_slots: apiData.total_slots ?? 0,
                mailslot_enabled: apiData.mailslot_enabled ?? false
            });

            if (!hasCapacity && currentTapes.length === 0) {
                telemetrySuccess = false;
            } else {
                telemetrySuccess = true;
            }
        } else {
            if (tapesRes.success && tapesRes.data?.tapes) {
                const onlineTapes = currentTapes.filter((t) => t.status !== 'offline').length;
                setStats({
                    cache_disk_percent: 0,
                    cpu_percent: 0,
                    ram_percent: 0,
                    total_capacity_bytes: currentTapes.filter((t) => !isCleaningTape(t)).reduce((acc, t) => acc + (t.capacity_bytes || 0), 0),
                    used_capacity_bytes: currentTapes.filter((t) => !isCleaningTape(t)).reduce((acc, t) => acc + (t.used_bytes || 0), 0),
                    tapes_online: onlineTapes,
                    total_slots: currentTapes.length,
                    mailslot_enabled: isDemoMode
                });
                telemetrySuccess = onlineTapes > 0;
            } else {
                newErrors.push('Failed to load system stats');
                if (!isDemoMode) setStats(null);
                telemetrySuccess = false;
            }
        }

        setIsLive(telemetrySuccess);
        setErrors(newErrors);
        setLoading(false);
    }, [isDemoMode, mockStats, mockDrives, mockJobs, mockTapes]);

    const { socket } = useSocket();

    useEffect(() => {
        queueMicrotask(() => {
            void fetchDashboardData(false);
        });
    }, [fetchDashboardData]);

    useEffect(() => {
        if (!socket) return;

        const handleUpdate = () => {
            void fetchDashboardData(true);
        };

        socket.on('state_update', handleUpdate);
        socket.on('job_update', handleUpdate);
        socket.on('job_progress', handleUpdate);

        return () => {
            socket.off('state_update', handleUpdate);
            socket.off('job_update', handleUpdate);
            socket.off('job_progress', handleUpdate);
        };
    }, [socket, fetchDashboardData]);

    const formatBytes = (bytes: number) => formatStorageBytes(bytes);

    const getTapeAtSlot = (slotNum: number) => {
        return tapes.find(t => t.location_type !== 'drive' && t.slot_number === slotNum);
    };

    const handleTapeClick = (tape: Tape, event: React.MouseEvent) => {
        if (!tape) return;

        if (event.shiftKey && lastClickedBarcode) {
            // Find indices in the current tapes list
            const lastIdx = tapes.findIndex(t => t.barcode === lastClickedBarcode);
            const currentIdx = tapes.findIndex(t => t.barcode === tape.barcode);

            if (lastIdx !== -1 && currentIdx !== -1) {
                const start = Math.min(lastIdx, currentIdx);
                const end = Math.max(lastIdx, currentIdx);
                const range = tapes.slice(start, end + 1).map(t => t.barcode);
                setSelectedBarcodes(prev => Array.from(new Set([...prev, ...range])));
            }
        } else if (event.ctrlKey || event.metaKey) {
            setSelectedBarcodes(prev =>
                prev.includes(tape.barcode)
                    ? prev.filter(b => b !== tape.barcode)
                    : [...prev, tape.barcode]
            );
        } else {
            setSelectedBarcodes([tape.barcode]);
            setSelectedTape(tape); // Keep single tape selection for ContextPanel compatibility
        }
        setLastClickedBarcode(tape.barcode);
    };

    const [selectedTape, setSelectedTape] = useState<Tape | null>(null);

    const getTapeStatus = (slotNum: number) => {
        const tape = getTapeAtSlot(slotNum);
        if (!tape) return 'empty';
        if (tape.status === 'offline') return 'offline';
        if (tape.status === 'in_use') return 'busy';
        if (tape.status === 'error') return 'error';
        return 'online';
    };

    // Loading state
    if (loading) {
        return (
            <div className="flex items-center justify-center h-96">
                <div className="flex flex-col items-center gap-4">
                    <AppIcon name="sync" className="text-4xl text-primary animate-spin" />
                    <span className="text-muted-foreground font-mono text-sm uppercase tracking-wider">Loading Dashboard...</span>
                </div>
            </div>
        );
    }

    // Error state (no data at all)
    if (!stats && tapes.length === 0 && jobs.length === 0) {
        return (
            <div className="flex items-center justify-center h-96">
                <div className="flex flex-col items-center gap-4 text-center">
                    <AppIcon name="error" className="text-4xl text-destructive-text" />
                    <span className="text-white font-bold">Failed to Load Dashboard</span>
                    <span className="text-muted-foreground text-sm max-w-md">
                        Could not connect to the backend API. Please ensure the backend is running and try again.
                    </span>
                    {errors.length > 0 && (
                        <div className="text-xs text-destructive font-mono mt-2">
                            {errors.join(' | ')}
                        </div>
                    )}
                    <button
                        onClick={() => window.location.reload()}
                        className="mt-4 px-4 py-2 bg-primary/10 border border-primary/30 text-primary hover:bg-primary hover:text-black rounded text-sm font-bold transition-all"
                    >
                        Retry
                    </button>
                </div>
            </div>
        );
    }

    const usedCapacity = stats ? formatBytes(stats.used_capacity_bytes) : '0 GB';
    const totalCapacity = stats ? formatBytes(stats.total_capacity_bytes) : '0 GB';
    const usedPercent = stats && stats.total_capacity_bytes > 0
        ? ((stats.used_capacity_bytes / stats.total_capacity_bytes) * 100).toFixed(1)
        : '0.0';
    const totalSlots = stats?.total_slots || (tapes.length > 0 ? tapes.length : 0);

    return (
        <div className="flex flex-col gap-6">

            {/* Error Banner if partial failures */}
            {errors.length > 0 && (
                <div className="bg-warning/10 border border-warning/30 rounded-md px-4 py-2 text-warning text-xs font-mono">
                    ⚠ Some data unavailable: {errors.join(', ')}
                </div>
            )}

            {/* KPI Grid */}
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
                {/* Card 1: Tapes Online */}
                <div className="bg-[#121214] border border-[#27272a] rounded-md p-4 flex flex-col justify-between group hover:border-primary/30 transition-colors">
                    <div className="flex justify-between items-start mb-2">
                        <span className="text-muted-foreground text-[10px] uppercase font-bold tracking-widest text-[#a1a1aa]">Tapes Online</span>
                        <CassetteTape className={`size-5 ${isLive ? 'text-primary' : 'text-[#3f3f46]'}`} />
                    </div>
                    <div className="flex items-baseline gap-2">
                        <span className="text-3xl font-bold font-mono text-white">{stats?.tapes_online ?? tapes.filter(t => t.status !== 'offline').length}</span>
                        <span className="text-xs text-muted-foreground font-mono">/ {totalSlots > 0 ? totalSlots : '--'} Slots</span>
                    </div>
                    <div className={`mt-3 flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider ${isLive ? 'text-primary' : 'text-[#3f3f46]'}`}>
                        <Activity className="size-3.5" />
                        <span>{tapes.filter(t => t.status === 'in_use').length} in use</span>
                        <span className="text-[#a1a1aa] font-normal lowercase ml-1">now</span>
                    </div>
                </div>

                <ThroughputWidget job={activeJob} />
                <StagingHealthWidget job={activeJob} />

                {/* Card 3: Archive Capacity */}
                <div className="bg-[#121214] border border-[#27272a] rounded-md p-4 flex flex-col justify-between group hover:border-primary/30 transition-colors">
                    <div className="flex justify-between items-start mb-2">
                        <span className="text-muted-foreground text-[10px] uppercase font-bold tracking-widest text-[#a1a1aa]">Archive Capacity</span>
                        <Database className="text-muted-foreground size-5" />
                    </div>
                    <div className="flex items-baseline gap-1">
                        <span className="text-2xl font-bold font-mono text-white">{usedCapacity.split(' ')[0]}</span>
                        <span className="text-xs text-muted-foreground font-mono">{usedCapacity.split(' ')[1] || ''} / {totalCapacity}</span>
                    </div>
                    <div className="mt-3 flex items-center justify-between text-[10px] font-bold uppercase tracking-wider">
                        <span className="text-[#a1a1aa]">{usedPercent}% Full</span>
                        <div className="flex items-center gap-1.5">
                            <span className={cn("size-1.5 rounded-full", isLive ? "bg-primary animate-pulse shadow-[0_0_5px_rgba(25,230,100,0.5)]" : "bg-destructive")}></span>
                            <span className={isLive ? "text-primary" : "text-destructive"}>{isLive ? 'Live' : 'Offline'}</span>
                        </div>
                    </div>
                </div>

                {/* Card 4: System Resources */}
                <div className="bg-[#121214] border border-[#27272a] rounded-md p-4 flex flex-col justify-between group hover:border-primary/30 transition-colors">
                    <div className="flex justify-between items-start mb-2">
                        <span className="text-muted-foreground text-[10px] uppercase font-bold tracking-widest text-[#a1a1aa]">System Resources</span>
                        <Activity className="text-muted-foreground size-5" />
                    </div>
                    <div className="flex flex-col gap-2 mt-1">
                        {/* Cache Disk - Largest */}
                        <div className="flex items-center justify-between">
                            <div className="flex items-center gap-2 w-16">
                                <HardDrive className={`size-3.5 flex-shrink-0 ${getResourceIconColor(stats?.cache_disk_percent ?? 0, isLive)}`} />
                                <span className="text-[10px] text-muted-foreground font-mono uppercase">Cache</span>
                            </div>
                            <div className="flex items-center gap-2">
                                <div className="w-24 h-2 bg-[#27272a] rounded-full overflow-hidden">
                                    <div className={`h-full rounded-full transition-all ${getResourceBarColor(stats?.cache_disk_percent ?? 0, isLive)}`} style={{ width: `${stats?.cache_disk_percent ?? 0}%` }}></div>
                                </div>
                                <span className="text-sm font-mono text-white w-10 text-right">{stats?.cache_disk_percent ?? '--'}%</span>
                            </div>
                        </div>
                        {/* CPU */}
                        <div className="flex items-center justify-between">
                            <div className="flex items-center gap-2 w-16">
                                <Cpu className={`size-3.5 flex-shrink-0 ${getResourceIconColor(stats?.cpu_percent ?? 0, isLive)}`} />
                                <span className="text-[10px] text-muted-foreground font-mono uppercase">CPU</span>
                            </div>
                            <div className="flex items-center gap-2">
                                <div className="w-24 h-2 bg-[#27272a] rounded-full overflow-hidden">
                                    <div className={`h-full rounded-full transition-all ${getResourceBarColor(stats?.cpu_percent ?? 0, isLive)}`} style={{ width: `${stats?.cpu_percent ?? 0}%` }}></div>
                                </div>
                                <span className="text-sm font-mono text-white w-10 text-right">{stats?.cpu_percent ?? '--'}%</span>
                            </div>
                        </div>
                        {/* RAM */}
                        <div className="flex items-center justify-between">
                            <div className="flex items-center gap-2 w-16">
                                <MemoryStick className={`size-3.5 flex-shrink-0 ${getResourceIconColor(stats?.ram_percent ?? 0, isLive)}`} />
                                <span className="text-[10px] text-muted-foreground font-mono uppercase">RAM</span>
                            </div>
                            <div className="flex items-center gap-2">
                                <div className="w-24 h-2 bg-[#27272a] rounded-full overflow-hidden">
                                    <div className={`h-full rounded-full transition-all ${getResourceBarColor(stats?.ram_percent ?? 0, isLive)}`} style={{ width: `${stats?.ram_percent ?? 0}%` }}></div>
                                </div>
                                <span className="text-sm font-mono text-white w-10 text-right">{stats?.ram_percent ?? '--'}%</span>
                            </div>
                        </div>
                    </div>
                </div>
            </div>

            {/* Two Column Layout: Visualizer & Details */}
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
                {/* Tape Visualizer */}
                <div className="lg:col-span-2 bg-[#121214] border border-[#27272a] rounded-md flex flex-col">
                    <div className="px-4 py-3 border-b border-[#27272a] flex justify-between items-center bg-[#18181b]/50">
                        <h2 className="text-[10px] font-bold text-white uppercase tracking-[0.2em] flex items-center gap-2">
                            <Grid className="text-primary size-3.5" />
                            Library Matrix
                        </h2>
                        <div className="flex gap-4 text-[9px] uppercase font-bold tracking-wider text-muted-foreground">
                            <div className="flex items-center gap-1.5"><div className="size-2 rounded-sm bg-primary/40 border border-primary/60"></div> Online</div>
                            <div className="flex items-center gap-1.5"><div className="size-2 rounded-sm bg-warning/40 border border-warning/60"></div> Busy</div>
                            <div className="flex items-center gap-1.5"><div className="size-2 rounded-sm bg-destructive/40 border border-destructive/60"></div> Error</div>
                            <div className="flex items-center gap-1.5"><div className="size-2 rounded-sm bg-[#27272a]"></div> Empty</div>
                        </div>
                    </div>
                    <div className="p-5">
                        {tapes.length === 0 ? (
                            <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
                                No tape data available
                            </div>
                        ) : (
                            <div className="grid grid-cols-6 sm:grid-cols-8 md:grid-cols-12 gap-2">
                                {Array.from({ length: totalSlots }).map((_, i) => {
                                    const slotNum = i + 1;
                                    const status = getTapeStatus(slotNum);
                                    const tape = getTapeAtSlot(slotNum);
                                    return (
                                        <button
                                            key={i}
                                            type="button"
                                            disabled={!tape}
                                            aria-label={tape ? `Slot ${String(slotNum).padStart(2, '0')}: ${tape.barcode}${tape.alias ? ` (${tape.alias})` : ''} (${status})` : `Slot ${String(slotNum).padStart(2, '0')}: Empty`}
                                            onClick={(e) => tape && handleTapeClick(tape, e)}
                                            draggable={!!tape}
                                            onDragStart={() => tape && handleDragStart(tape)}
                                            onDragOver={(e) => {
                                                e.preventDefault();
                                                if (draggingTape && !tape) {
                                                    e.currentTarget.classList.add('border-primary');
                                                    e.currentTarget.classList.add('bg-primary/5');
                                                }
                                            }}
                                            onDragLeave={(e) => {
                                                e.currentTarget.classList.remove('border-primary');
                                                e.currentTarget.classList.remove('bg-primary/5');
                                            }}
                                            onDrop={(e) => {
                                                e.preventDefault();
                                                e.currentTarget.classList.remove('border-primary');
                                                e.currentTarget.classList.remove('bg-primary/5');
                                                if (draggingTape && !tape) {
                                                    handleTapeMove(draggingTape.barcode, 'slot', slotNum);
                                                    setDraggingTape(null);
                                                }
                                            }}
                                            className={cn(
                                                "aspect-[3/4] rounded-sm flex items-center justify-center relative group cursor-pointer transition-all border disabled:cursor-default",
                                                selectedBarcodes.includes(tape?.barcode || '') ? "ring-2 ring-primary ring-offset-1 ring-offset-black z-10" : "",
                                                status === 'busy' ? "bg-warning/10 border-warning text-warning animate-pulse" :
                                                    status === 'error' ? "bg-destructive/10 border-destructive text-destructive" :
                                                        status === 'offline' ? "bg-[#18181b] border-[#27272a] text-[#3f3f46]" :
                                                            status === 'empty' ? "bg-[#27272a]/20 border-white/5 text-[#27272a]" :
                                                                "bg-primary/10 border-primary/30 text-primary-dim hover:bg-primary/20 hover:border-primary shadow-[0_0_15px_rgba(25,230,100,0.05)]"
                                            )}
                                        >
                                            <span className={cn(
                                                "text-[8px] font-mono absolute top-0.5 left-1 font-bold",
                                                status === 'empty' ? "text-[#3f3f46]" : "text-white/60"
                                            )}>{String(slotNum).padStart(2, '0')}</span>
                                            {status !== 'empty' && (
                                                <CassetteTape className="size-5" />
                                            )}
                                            {/* Tooltip on hover */}
                                            {tape && (
                                                <div className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 px-2 py-1 bg-[#18181b] border border-[#27272a] rounded text-[8px] font-bold text-white uppercase tracking-wider whitespace-nowrap opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 transition-opacity pointer-events-none z-10 shadow-xl flex items-center gap-1">
                                                    {tape.trust_status === 'trusted' && <ShieldCheck className="size-2.5 text-primary" />}
                                                    {tape.trust_status === 'untrusted' && <AlertTriangle className="size-2.5 text-destructive" />}
                                                    {tape.trust_status === 'partial' && <Ban className="size-2.5 text-warning" />}
                                                    {tape.barcode} {tape.alias ? `| ${tape.alias}` : ''}
                                                </div>
                                            )}
                                        </button>
                                    );
                                })}
                            </div>
                        )}
                    </div>
                </div>

                {/* Drive Status / Quick Actions */}
                <div className="bg-[#121214] border border-[#27272a] rounded-md flex flex-col h-full">
                    <div className="px-4 py-3 border-b border-[#27272a] bg-[#18181b]/50">
                        <h2 className="text-[10px] font-bold text-white uppercase tracking-[0.2em] flex items-center gap-2">
                            <Server className="text-primary size-3.5" />
                            Drive Status
                        </h2>
                    </div>
                    <div className="p-4 flex flex-col gap-4 flex-1">
                        {drives.length === 0 ? (
                            <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
                                No drive data available
                            </div>
                        ) : (
                            drives.map((drive, i) => (
                                <div
                                    key={i}
                                    onDragOver={(e) => {
                                        e.preventDefault();
                                        if (draggingTape && !drive.current_tape) {
                                            e.currentTarget.classList.add('border-primary/50');
                                            e.currentTarget.classList.add('bg-primary/5');
                                        }
                                    }}
                                    onDragLeave={(e) => {
                                        e.currentTarget.classList.remove('border-primary/50');
                                        e.currentTarget.classList.remove('bg-primary/5');
                                    }}
                                    onDrop={(e) => {
                                        e.preventDefault();
                                        e.currentTarget.classList.remove('border-primary/50');
                                        e.currentTarget.classList.remove('bg-primary/5');
                                        if (draggingTape && !drive.current_tape) {
                                            handleTapeMove(draggingTape.barcode, 'drive', i);
                                            setDraggingTape(null);
                                        }
                                    }}
                                    className="bg-[#18181b] border border-[#27272a] rounded p-3 relative overflow-hidden group transition-all"
                                >
                                    <div className="flex justify-between items-center mb-1">
                                        <span className="font-mono text-[10px] text-white font-bold tracking-wider">{drive.id} [{drive.type}]</span>
                                        <span className={cn(
                                            "text-[8px] px-1.5 py-0.5 rounded border font-bold uppercase",
                                            drive.status === 'busy' ? "bg-warning/20 text-warning border-warning/20" :
                                                drive.status === 'error' ? "bg-destructive/20 text-destructive border-destructive/20" :
                                                    "bg-primary/20 text-primary border-primary/20"
                                        )}>
                                            {drive.status === 'busy' ? 'Writing' : drive.status === 'idle' ? 'Idle' : drive.status}
                                        </span>
                                    </div>
                                    <div className="flex items-center gap-2 mb-2">
                                        <AppIcon
                                            name={drive.status === 'busy' ? 'settings' : 'check_circle'}
                                            className={cn(
                                                "text-sm",
                                                drive.status === 'busy' ? "text-warning animate-spin" : "text-primary"
                                            )}
                                        />
                                        <span className="text-[10px] text-muted-foreground truncate uppercase font-bold tracking-wider">
                                            {drive.current_tape ? `Job: ${drive.current_tape}` : 'Ready for task'}
                                        </span>
                                    </div>

                                    {/* Predictive Drive Health & Readiness */}
                                    {(() => {
                                        const healthEntry = driveHealth[String(drive.id)] || driveHealth[String(i)] || Object.values(driveHealth)[i];
                                        const stats = healthEntry?.alert_stats;
                                        const critCount = stats?.critical ?? 0;
                                        const warnCount = stats?.warning ?? 0;
                                        const alertTotal = stats?.total ?? 0;
                                        return (
                                            <div className="mb-3 px-2 py-1.5 bg-black/25 rounded flex flex-col gap-1">
                                                <div className="flex items-center justify-between gap-2">
                                                    <div className="flex items-center gap-1.5">
                                                        <span className={cn(
                                                            "size-1.5 rounded-full",
                                                            !healthEntry ? "bg-[#71717a]" :
                                                                healthEntry.status === 'healthy' ? "bg-primary" :
                                                                    healthEntry.status === 'degraded' ? "bg-amber-400" : "bg-destructive"
                                                        )}></span>
                                                        <span className="text-[9px] font-bold text-[#e4e4e7] uppercase tracking-tighter">30d Drive Health</span>
                                                    </div>
                                                    {healthEntry ? (
                                                        <span className={cn(
                                                            "font-mono text-[10px] font-bold",
                                                            healthEntry.status === 'healthy' ? "text-primary" :
                                                                healthEntry.status === 'degraded' ? "text-amber-300" : "text-destructive-text"
                                                        )}>
                                                            {healthEntry.score}% {healthEntry.status}
                                                            {alertTotal > 0 ? ` · ${critCount} crit / ${warnCount} warn` : ' · 0 alerts'}
                                                        </span>
                                                    ) : (
                                                        <span className="font-mono text-[9px] text-[#a1a1aa]">No Telemetry</span>
                                                    )}
                                                </div>
                                                {drive.cleaning_needed && (
                                                    <div className="text-[9px] font-mono text-amber-300 uppercase">Cleaning Requested</div>
                                                )}
                                            </div>
                                        );
                                    })()}

                                    <div className="w-full bg-[#09090b] rounded-full h-1">
                                        <div className={cn(
                                            "h-full rounded-full",
                                            drive.status === 'busy' ? "bg-warning animate-pulse" : "bg-primary"
                                        )} style={{ width: drive.status === 'busy' ? '45%' : '0%' }}></div>
                                    </div>
                                    <div className={cn(
                                        "absolute right-0 top-0 bottom-0 w-1",
                                        drive.status === 'busy' ? "bg-warning" : "bg-primary"
                                    )}></div>

                                    {/* Drive Manual Controls (accessible without hover requirement) */}
                                    <div className="mt-2 pt-2 border-t border-[#27272a] flex items-center justify-around gap-2">
                                        <button
                                            type="button"
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                setConfirmModal({
                                                    isOpen: true,
                                                    title: 'Unload Tape',
                                                    message: `Unload tape from Drive ${drive.id}? The tape will be moved back to its library slot.`,
                                                    variant: 'info',
                                                    onConfirm: async () => {
                                                        const res = await api.unloadTape(i);
                                                        if (!res.success) {
                                                            showToast(res.error || 'Failed to unload tape', 'error');
                                                        } else {
                                                            await fetchDashboardData(true);
                                                        }
                                                    }
                                                });
                                            }}
                                            disabled={drive.status === 'busy' || !drive.current_tape}
                                            className="flex-1 py-1.5 bg-[#27272a] hover:bg-[#3f3f46] text-[#d4d4d8] hover:text-white rounded text-[9px] font-bold uppercase tracking-wider flex items-center justify-center gap-1 disabled:opacity-30 disabled:cursor-not-allowed"
                                            title="Unload Tape to Slot"
                                        >
                                            <AppIcon name="eject" className="text-[14px]" />
                                            Unload
                                        </button>
                                        <button
                                            type="button"
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                setEraseModal({
                                                    isOpen: true,
                                                    barcode: drive.current_tape || '',
                                                    drive: i,
                                                    mode: 'quick',
                                                    isBulk: false,
                                                    barcodes: []
                                                });
                                            }}
                                            disabled={drive.status === 'busy' || !drive.current_tape}
                                            className="flex-1 py-1.5 bg-destructive/15 hover:bg-destructive border border-destructive/30 text-destructive-text hover:text-white rounded text-[9px] font-bold uppercase tracking-wider flex items-center justify-center gap-1 disabled:opacity-30 disabled:cursor-not-allowed"
                                            title="Erase/Format Tape"
                                        >
                                            <AppIcon name="format_underlined" className="text-[14px]" />
                                            Erase
                                        </button>
                                    </div>
                                </div>
                            ))
                        )}
                    </div>

                    {/* Quick Action Area */}
                    <div className="p-4 border-t border-[#27272a] bg-[#18181b]/50">
                        <button
                            type="button"
                            onClick={() => navigate('/jobs?action=create')}
                            className="w-full flex items-center justify-center gap-2 py-2 rounded text-[10px] font-bold transition-all uppercase tracking-[0.15em] border bg-primary/10 border-primary/30 text-primary hover:bg-primary hover:text-black"
                        >
                            <AppIcon name="add" className="text-sm" />
                            Queue New Job
                        </button>
                    </div>
                </div>
            </div>

            {/* Recent Activity Table */}
            <div className="bg-[#121214] border border-[#27272a] rounded-md flex flex-col mb-6">
                <div className="px-4 py-3 border-b border-[#27272a] flex justify-between items-center bg-[#18181b]/50">
                    <h2 className="text-[10px] font-bold text-white uppercase tracking-[0.2em] flex items-center gap-2">
                        <AppIcon name="history" className="text-primary text-sm" />
                        Event Log
                    </h2>
                    <button
                        type="button"
                        onClick={() => navigate('/jobs?tab=all')}
                        className="text-[10px] text-muted-foreground hover:text-white flex items-center gap-1 transition-colors font-bold uppercase tracking-wider"
                    >
                        View All
                        <AppIcon name="arrow_forward" className="text-[14px]" />
                    </button>
                </div>
                <div className="overflow-x-auto">
                    {jobs.length === 0 ? (
                        <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
                            No job data available
                        </div>
                    ) : (
                        <table className="w-full text-left border-collapse">
                            <thead className="bg-[#18181b]/30 text-[9px] uppercase text-muted-foreground font-bold tracking-widest">
                                <tr>
                                    <th className="px-4 py-3 border-b border-[#27272a]">Job ID</th>
                                    <th className="px-4 py-3 border-b border-[#27272a]">Type</th>
                                    <th className="px-4 py-3 border-b border-[#27272a]">Status</th>
                                    <th className="px-4 py-3 border-b border-[#27272a]">Progress</th>
                                    <th className="px-4 py-3 border-b border-[#27272a] text-right">Time ({getDisplayTimeZone()})</th>
                                </tr>
                            </thead>
                            <tbody className="text-[11px] divide-y divide-[#27272a] font-medium tracking-wide">
                                {jobs.slice(0, 5).map((job) => {
                                    const typeLabel = formatJobTypeLabel(job.job_type || job.type);
                                    const normType = String(job.job_type || job.type || '').toLowerCase();
                                    return (
                                    <tr key={job.id} className="group hover:bg-white/5 transition-colors">
                                        <td className="px-4 py-3 font-mono text-white group-hover:text-primary transition-colors">JOB-{job.id}</td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center gap-2">
                                                <AppIcon
                                                    name={normType === 'backup' || normType === 'archive' ? 'cloud_upload' : normType === 'verify' || normType === 'verification' ? 'verified' : 'restore'}
                                                    className="text-muted-foreground text-[14px]"
                                                />
                                                <span className="uppercase text-[10px] font-bold tracking-wider">{typeLabel}</span>
                                            </div>
                                        </td>
                                        <td className="px-4 py-3">
                                            <span className={cn(
                                                "inline-flex items-center gap-1.5 px-2 py-0.5 rounded text-[9px] font-bold uppercase tracking-wider border relative overflow-hidden transition-all",
                                                job.status === 'completed' ? "bg-primary/10 text-primary border-primary/20" :
                                                    job.status === 'running' ? "bg-primary/5 text-primary border-primary/50 shadow-[0_0_10px_rgba(25,230,100,0.2)] animate-pulse" :
                                                        (job.status === 'failed' || job.status === 'error') ? "bg-destructive/15 text-destructive-text border-destructive/30" :
                                                            job.status === 'warning' || job.status === 'queued_waiting_media' || job.status === 'waiting_for_drive' ? "bg-amber-500/15 text-amber-300 border-amber-500/30" :
                                                                job.status === 'queued' ? "bg-primary/5 text-primary/70 border-primary/20" :
                                                                    "bg-muted/10 text-muted-foreground border-muted/20"
                                            )}>
                                                {(job.status === 'running' || job.status === 'queued_waiting_media') && (
                                                    <span className="absolute inset-0 border-2 border-primary/40 rounded animate-pulse"></span>
                                                )}
                                                <span className="size-1 rounded-full"
                                                    style={{
                                                        backgroundColor:
                                                            job.status === 'completed' ? 'var(--color-primary)' :
                                                                job.status === 'running' ? 'var(--color-primary)' :
                                                                    (job.status === 'failed' || job.status === 'error') ? 'var(--color-destructive)' :
                                                                        job.status === 'warning' || job.status === 'queued_waiting_media' || job.status === 'waiting_for_drive' ? 'var(--color-warning)' :
                                                                            'var(--color-muted-foreground)'
                                                    }}
                                                ></span>
                                                {job.status ? job.status.replace(/_/g, ' ') : ''}
                                            </span>
                                        </td>
                                        <td className="px-4 py-3 font-mono text-muted-foreground">{job.progress}%</td>
                                        <td className="px-4 py-3 text-right text-muted-foreground font-mono">
                                            {formatLocalTimestamp(job.created_at)}
                                        </td>
                                    </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    )}
                </div>
            </div>
            {/* Tape Detail Side Panel (ContextPanel) */}
            <ContextPanel
                tape={selectedTape}
                isOpen={!!selectedTape}
                onClose={() => setSelectedTape(null)}
                onRestore={() => setShowRestoreWizard(true)}
                showViewAction={true}
            />

            {/* Backdrop for detail panel */}
            {selectedTape && (
                <div
                    className="fixed inset-0 bg-black/40 z-40 transition-opacity duration-300"
                    onClick={() => setSelectedTape(null)}
                />
            )}
            {/* Restore Wizard */}
            <RestoreWizard
                isOpen={showRestoreWizard}
                onClose={() => setShowRestoreWizard(false)}
                onSuccess={() => {
                    // Logic to refresh or navigate
                    navigate('/jobs')
                }}
            />
            {/* Modals */}
            <ConfirmationModal
                isOpen={confirmModal.isOpen}
                onClose={() => setConfirmModal(prev => ({ ...prev, isOpen: false }))}
                onConfirm={confirmModal.onConfirm}
                title={confirmModal.title}
                message={confirmModal.message}
                variant={confirmModal.variant}
            />

            <PromptModal
                isOpen={promptModal.isOpen}
                onClose={() => setPromptModal(prev => ({ ...prev, isOpen: false }))}
                onConfirm={promptModal.onConfirm}
                title={promptModal.title}
                message={promptModal.message}
                placeholder={promptModal.placeholder}
                variant={promptModal.variant}
                confirmText="Confirm Action"
            />
            {/* Bulk Actions Bar */}
            {selectedBarcodes.length > 1 && (
                <div className="fixed bottom-8 left-1/2 -translate-x-1/2 z-50 animate-in slide-in-from-bottom-8 duration-500">
                    <div className="bg-[#18181b]/90 backdrop-blur-md border border-primary/30 rounded-full px-6 py-3 shadow-[0_0_50px_rgba(25,230,100,0.15)] flex items-center gap-6">
                        <div className="flex items-center gap-2 pr-6 border-r border-white/10">
                            <span className="text-primary font-bold font-mono text-lg">{selectedBarcodes.length}</span>
                            <span className="text-[10px] text-[#a1a1aa] font-bold uppercase tracking-widest">Tapes Selected</span>
                        </div>

                        <div className="flex items-center gap-2">
                            <button
                                onClick={() => {
                                    setConfirmModal({
                                        isOpen: true,
                                        title: 'Bulk Format Tapes',
                                        message: `Are you sure you want to format ${selectedBarcodes.length} tapes? All data on these tapes will be permanently erased.`,
                                        variant: 'warning',
                                        onConfirm: async () => {
                                            try {
                                                const res = await api.post('/api/library/bulk-format', { barcodes: selectedBarcodes, confirmation: 'BULK_FORMAT' })
                                                if (res.success) {
                                                    setSelectedBarcodes([])
                                                    showToast("Bulk format started.", "success")
                                                } else {
                                                    showToast(res.error || "Bulk format failed", "error")
                                                }
                                            } catch (e: unknown) {
                                                showToast("Action failed: " + getErrorMessage(e, "Unknown error"), "error")
                                            }
                                        }
                                    })
                                }}
                                className="px-4 py-1.5 bg-primary/10 hover:bg-primary hover:text-black border border-primary/30 text-primary rounded-full text-[10px] font-bold uppercase tracking-widest transition-all flex items-center gap-1.5"
                            >
                                <AppIcon name="format_underlined" className="text-[16px]" />
                                Format
                            </button>

                            <button
                                onClick={() => {
                                    setEraseModal({
                                        isOpen: true,
                                        barcode: '',
                                        drive: 0,
                                        mode: 'quick',
                                        isBulk: true,
                                        barcodes: [...selectedBarcodes]
                                    });
                                }}
                                className="px-4 py-1.5 bg-destructive/10 hover:bg-destructive text-destructive hover:text-white border border-destructive/30 rounded-full text-[10px] font-bold uppercase tracking-widest transition-all flex items-center gap-1.5"
                            >
                                <AppIcon name="delete_forever" className="text-[16px]" />
                                Erase
                            </button>

                            <button
                                onClick={() => setSelectedBarcodes([])}
                                className="px-3 py-1.5 text-[#a1a1aa] hover:text-white text-[10px] font-bold uppercase tracking-widest"
                            >
                                Cancel
                            </button>
                        </div>
                    </div>
                </div>
            )}

            {/* Erase Mode Selection Modal */}
            <Modal
                isOpen={eraseModal.isOpen}
                onClose={() => setEraseModal(prev => ({ ...prev, isOpen: false }))}
                ariaLabel={eraseModal.isBulk ? `Erase ${eraseModal.barcodes.length} Tapes` : `Erase ${eraseModal.barcode}`}
                className="bg-black/70"
                panelClassName="bg-[#121214] border border-[#27272a] rounded-lg w-full max-w-md shadow-2xl"
            >
                        <div className="p-4 border-b border-[#27272a]">
                            <h3 className="text-white text-sm font-bold uppercase tracking-widest flex items-center gap-2">
                                <AppIcon name="warning" className="text-destructive-text text-lg" />
                                {eraseModal.isBulk ? `Erase ${eraseModal.barcodes.length} Tapes` : `Erase ${eraseModal.barcode}`}
                            </h3>
                        </div>
                        <div className="p-4 space-y-3">
                            <p className="text-[11px] text-[#a1a1aa] uppercase tracking-wider font-bold mb-2">Select Erase Mode</p>
                            {([
                                { value: 'quick' as const, label: 'Quick Erase', time: '~5 seconds', desc: 'Writes EOD marker at start of tape. Data not physically removed.', icon: 'bolt' },
                                { value: 'format' as const, label: 'Reformat (LTFS)', time: '~30 seconds', desc: 'Reinitializes LTFS filesystem. Tape ready for immediate use.', icon: 'format_paint' },
                                { value: 'secure' as const, label: 'Secure Erase', time: '4-10 hours', desc: 'Full physical overwrite. Forensically unrecoverable.', icon: 'shield_lock' },
                            ]).map(opt => (
                                <button
                                    type="button"
                                    key={opt.value}
                                    onClick={() => setEraseModal(prev => ({ ...prev, mode: opt.value }))}
                                    className={`w-full text-left p-3 rounded-md border transition-all ${eraseModal.mode === opt.value
                                        ? 'border-primary bg-primary/10 text-white'
                                        : 'border-[#27272a] bg-[#18181b] text-[#a1a1aa] hover:border-[#3f3f46]'
                                        }`}
                                >
                                    <div className="flex items-center justify-between">
                                        <div className="flex items-center gap-2">
                                            <AppIcon name={opt.icon} className={`text-base ${eraseModal.mode === opt.value ? 'text-primary' : 'text-[#52525b]'}`} />
                                            <span className="text-xs font-bold uppercase tracking-wider">{opt.label}</span>
                                        </div>
                                        <span className={`text-[10px] font-mono ${eraseModal.mode === opt.value ? 'text-primary' : 'text-[#52525b]'}`}>{opt.time}</span>
                                    </div>
                                    <p className="text-[10px] text-[#a1a1aa] mt-1 ml-7">{opt.desc}</p>
                                </button>
                            ))}
                        </div>
                        <div className="p-4 border-t border-[#27272a]">
                            <p className="text-[10px] text-destructive font-mono mb-2">
                                {eraseModal.isBulk
                                    ? `Type BULK_WIPE to confirm erasing ${eraseModal.barcodes.length} tapes.`
                                    : `Type the barcode "${eraseModal.barcode}" to confirm.`
                                }
                            </p>
                            <form onSubmit={async (e) => {
                                e.preventDefault();
                                if (submittingErase) return;
                                const input = (e.currentTarget.elements.namedItem('confirm') as HTMLInputElement).value;
                                const expected = eraseModal.isBulk ? 'BULK_WIPE' : eraseModal.barcode;
                                if (input !== expected) return;

                                setSubmittingErase(true);
                                try {
                                    if (eraseModal.isBulk) {
                                        const res = await api.post('/api/library/bulk-wipe', {
                                            barcodes: eraseModal.barcodes,
                                            confirmation: 'BULK_WIPE',
                                            erase_mode: eraseModal.mode
                                        });
                                        if (res.success) {
                                            setSelectedBarcodes([]);
                                            setEraseModal(prev => ({ ...prev, isOpen: false }));
                                            showToast('Bulk erase started.', 'success');
                                        } else {
                                            showToast(res.error || 'Bulk erase failed', 'error');
                                        }
                                    } else {
                                        const res = await api.wipeTape(eraseModal.barcode, eraseModal.drive, eraseModal.mode);
                                        if (res.success) {
                                            setEraseModal(prev => ({ ...prev, isOpen: false }));
                                            showToast(`Erase started for tape ${eraseModal.barcode}.`, 'success');
                                        } else {
                                            showToast(res.error || 'Erase failed', 'error');
                                        }
                                    }
                                } catch (err: unknown) {
                                    showToast('Erase failed: ' + getErrorMessage(err, 'Unknown error'), 'error');
                                } finally {
                                    setSubmittingErase(false);
                                }
                            }}>
                                <div className="flex gap-2">
                                    <input
                                        name="confirm"
                                        type="text"
                                        placeholder={eraseModal.isBulk ? 'Type BULK_WIPE...' : 'Type barcode...'}
                                        autoFocus
                                        className="flex-1 bg-[#18181b] border border-[#27272a] rounded px-3 py-2 text-white text-xs font-mono placeholder:text-[#3f3f46] focus:outline-none focus:border-primary"
                                    />
                                    <button
                                        type="submit"
                                        disabled={submittingErase}
                                        className="px-4 py-2 bg-destructive hover:bg-destructive/80 text-white rounded text-[10px] font-bold uppercase tracking-wider transition-colors disabled:opacity-50"
                                    >
                                        {submittingErase ? 'Working...' : 'Confirm'}
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => setEraseModal(prev => ({ ...prev, isOpen: false }))}
                                        className="px-3 py-2 text-[#a1a1aa] hover:text-white text-[10px] font-bold uppercase tracking-wider"
                                    >
                                        Cancel
                                    </button>
                                </div>
                            </form>
                        </div>
            </Modal>
        </div>
    );
}

function cn(...inputs: Array<string | false | null | undefined>) {
    return inputs.filter(Boolean).join(' ');
}
