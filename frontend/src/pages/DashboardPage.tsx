import { useNavigate } from "react-router-dom"
import { useState, useEffect, useCallback, useRef } from "react"
import { api, Job, Tape } from "../lib/api"
import { getErrorMessage } from "../lib/errors"
import RestoreWizard from "@/components/RestoreWizard"
import ConfirmationModal from "@/components/ui/ConfirmationModal"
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
import EraseTapeModal from "@/components/tapes/EraseTapeModal"
import { StagingHealthWidget } from "@/components/StagingHealthWidget"
import {
    formatJobTypeLabel,
    formatLocalTimestamp,
    formatStorageBytes,
    getDisplayTimeZone,
    getJobDisplayProgress,
    getJobTypeIcon,
    isActiveJobStatus,
    normalizeRestoreJobRecord,
} from "@/lib/format"
import { isCleaningTape, isPlaceholderTape } from "@/lib/media"


interface DriveInfo {
    id: string | number;
    type: string;
    status: 'idle' | 'busy' | 'error' | 'offline' | 'reading' | 'writing';
    current_tape?: string;
    cleaning_needed?: boolean;
    active_operation?: string;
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

    const [eraseModal, setEraseModal] = useState<{
        isOpen: boolean;
        barcode: string;
        drive: number;
        isBulk: boolean;
        barcodes: string[];
        wormLocked: boolean;
    }>({
        isOpen: false, barcode: '', drive: 0, isBulk: false, barcodes: [], wormLocked: false
    });

    const [draggingTape, setDraggingTape] = useState<Tape | null>(null);
    const inFlightRef = useRef(false);
    const mountedRef = useRef(true);
    useEffect(() => {
        mountedRef.current = true;
        return () => {
            mountedRef.current = false;
        };
    }, []);

    const isDriveBusyStatus = (status: string | undefined) => {
        const s = String(status || '').toLowerCase();
        return s === 'busy' || s === 'writing' || s === 'reading';
    };

    const isTapeDragBlocked = (tape: Tape | undefined) => {
        if (!tape) return true;
        if (activeJob) return true;
        if (tape.status === 'in_use') return true;
        return drives.some(d => d.current_tape === tape.barcode && isDriveBusyStatus(d.status));
    };

    const handleDragStart = (tape: Tape, e?: React.DragEvent) => {
        if (isTapeDragBlocked(tape)) {
            e?.preventDefault();
            return;
        }
        setDraggingTape(tape);
    };

    const handleTapeMove = async (barcode: string, destType: 'slot' | 'drive', destValue: number) => {
        if (activeJob) {
            showToast('Cannot move tapes while a job is active', 'warning');
            return;
        }

        const sourceTape = tapes.find(t => t.barcode === barcode);
        if (!sourceTape) return;

        if (sourceTape.status === 'in_use') {
            showToast(`Tape ${barcode} is currently in use and cannot be moved`, 'warning');
            return;
        }

        if (destType === 'drive') {
            const targetDrive = drives[destValue];
            if (targetDrive && (targetDrive.current_tape || isDriveBusyStatus(targetDrive.status))) {
                showToast(`Drive ${targetDrive.id} is busy or already contains media`, 'warning');
                return;
            }
        } else {
            const occupiedSlot = tapes.find(t => t.location_type !== 'drive' && t.slot_number === destValue);
            if (occupiedSlot) {
                showToast(`Slot ${String(destValue).padStart(3, '0')} is already occupied`, 'warning');
                return;
            }
        }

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
                    showToast(`Move failed: ${getErrorMessage(e, 'Unknown error')}`, 'error');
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

        if (inFlightRef.current) return;
        inFlightRef.current = true;

        if (!silent) {
            setLoading(true);
        }
        try {
            const [jobsSettled, restoresSettled, tapesSettled, drivesSettled, healthSettled, statsSettled] = await Promise.allSettled([
                api.getJobs(10),
                api.getRestoreJobs(10, 0),
                api.getTapes(),
                api.getDriveHealth(),
                api.getPredictiveDriveHealth(),
                api.getSystemStats(),
            ]);
            if (!mountedRef.current) return;

            const newErrors: string[] = [];
            let telemetrySuccess = false;
            let currentTapes: Tape[] = [];
            let hasCapacity = false;

            const jobsRes = jobsSettled.status === 'fulfilled' ? jobsSettled.value : { success: false, data: undefined };
            const restoresRes = restoresSettled.status === 'fulfilled' ? restoresSettled.value : { success: false, data: undefined };
            const tapesRes = tapesSettled.status === 'fulfilled' ? tapesSettled.value : { success: false, data: undefined };
            const drivesRes = drivesSettled.status === 'fulfilled' ? drivesSettled.value : { success: false, data: undefined };
            const healthRes = healthSettled.status === 'fulfilled' ? healthSettled.value : { success: false, data: undefined };
            const statsRes = statsSettled.status === 'fulfilled' ? statsSettled.value : { success: false, data: undefined };

            const mergedJobs: Job[] = [];
            if (jobsRes.success && jobsRes.data) {
                mergedJobs.push(...(jobsRes.data.jobs || []));
                telemetrySuccess = true;
            } else {
                newErrors.push('Failed to load jobs');
            }
            if (restoresRes.success && restoresRes.data?.jobs) {
                mergedJobs.push(...restoresRes.data.jobs.map((rj) => normalizeRestoreJobRecord(rj)));
                telemetrySuccess = true;
            }
            mergedJobs.sort((a, b) => new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime());
            setJobs(mergedJobs);
            setActiveJob(mergedJobs.find(j => isActiveJobStatus(j.status)) || null);

            if (tapesRes.success && tapesRes.data) {
                currentTapes = (tapesRes.data.tapes || []).filter((t) => !isPlaceholderTape(t));
                setTapes(currentTapes);
                telemetrySuccess = true;
            } else {
                newErrors.push('Failed to load tapes');
            }

            if (drivesRes.success && drivesRes.data?.drives) {
                setDrives(drivesRes.data.drives.map(d => ({
                    id: d.id,
                    type: d.type,
                    status: d.status as DriveInfo['status'],
                    current_tape: d.current_tape,
                    cleaning_needed: Boolean(d.cleaning_needed),
                    active_operation: d.active_operation,
                })));
                telemetrySuccess = true;
            } else {
                newErrors.push('Failed to load drive status');
            }

            if (healthRes.success && healthRes.data) {
                const rawResp = healthRes.data as unknown as { data?: Record<string, DrivePredictiveSummary> } | Record<string, DrivePredictiveSummary>;
                const rawHealth = ('data' in rawResp && rawResp.data ? rawResp.data : rawResp) as Record<string, DrivePredictiveSummary>;
                setDriveHealth(rawHealth);
            }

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
        } finally {
            inFlightRef.current = false;
            if (mountedRef.current) setLoading(false);
        }
    }, [isDemoMode, mockStats, mockDrives, mockJobs, mockTapes]);

    const { socket } = useSocket();

    useEffect(() => {
        queueMicrotask(() => {
            void fetchDashboardData(false);
        });
    }, [fetchDashboardData]);

    useEffect(() => {
        if (!socket) return;

        let pendingTimer: ReturnType<typeof setTimeout> | null = null;
        let lastRefreshAt = 0;
        const THROTTLE_MS = 1500;

        const handleUpdate = () => {
            const now = Date.now();
            const elapsed = now - lastRefreshAt;
            if (elapsed >= THROTTLE_MS) {
                lastRefreshAt = now;
                void fetchDashboardData(true);
            } else if (!pendingTimer) {
                pendingTimer = setTimeout(() => {
                    pendingTimer = null;
                    lastRefreshAt = Date.now();
                    void fetchDashboardData(true);
                }, THROTTLE_MS - elapsed);
            }
        };

        socket.on('state_update', handleUpdate);
        socket.on('job_update', handleUpdate);
        socket.on('job_progress', handleUpdate);

        return () => {
            if (pendingTimer) {
                clearTimeout(pendingTimer);
                pendingTimer = null;
            }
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
                        type="button"
                        onClick={() => void fetchDashboardData(false)}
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
            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-5 gap-4 mb-6">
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
                                            draggable={!!tape && !isTapeDragBlocked(tape)}
                                            onDragStart={(e) => tape && handleDragStart(tape, e)}
                                            onDragOver={(e) => {
                                                e.preventDefault();
                                                if (draggingTape && !tape && !activeJob) {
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
                                                if (draggingTape && !tape && !activeJob) {
                                                    handleTapeMove(draggingTape.barcode, 'slot', slotNum);
                                                    setDraggingTape(null);
                                                } else if (activeJob && draggingTape) {
                                                    showToast('Cannot move tapes while a job is active', 'warning');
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
                                        if (draggingTape && !drive.current_tape && !isDriveBusyStatus(drive.status) && !activeJob) {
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
                                        if (draggingTape && !drive.current_tape && !isDriveBusyStatus(drive.status) && !activeJob) {
                                            handleTapeMove(draggingTape.barcode, 'drive', i);
                                            setDraggingTape(null);
                                        } else if (draggingTape) {
                                            showToast(activeJob ? 'Cannot move tapes while a job is active' : `Drive ${drive.id} is busy or occupied`, 'warning');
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
                                            {drive.status === 'busy'
                                                ? (drive.active_operation ? formatJobTypeLabel(drive.active_operation) : 'Busy')
                                                : drive.status === 'idle' ? 'Idle' : drive.status}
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
                                            {drive.current_tape ? `Tape: ${drive.current_tape}` : 'Ready for task'}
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

                                    <div className="w-full bg-[#09090b] rounded-full h-1 overflow-hidden">
                                        <div className={cn(
                                            "h-full rounded-full",
                                            drive.status === 'busy' ? "bg-warning animate-pulse w-full" : "bg-primary w-0"
                                        )}></div>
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
                                            disabled={isDriveBusyStatus(drive.status) || !drive.current_tape}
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
                                                const driveTape = tapes.find(t => t.barcode === drive.current_tape);
                                                setEraseModal({
                                                    isOpen: true,
                                                    barcode: drive.current_tape || '',
                                                    drive: i,
                                                    isBulk: false,
                                                    barcodes: [],
                                                    wormLocked: Boolean(driveTape?.worm_lock)
                                                });
                                            }}
                                            disabled={isDriveBusyStatus(drive.status) || !drive.current_tape}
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
                                    const isRestoreRec = Boolean(job.is_restore_record);
                                    const display = getJobDisplayProgress(job);
                                    const rowKey = isRestoreRec ? `RST-${job.id}` : `JOB-${job.id}`;
                                    return (
                                    <tr key={rowKey} className="group hover:bg-white/5 transition-colors">
                                        <td className="px-4 py-3 font-mono text-white group-hover:text-primary transition-colors">{rowKey}</td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center gap-2">
                                                <AppIcon
                                                    name={getJobTypeIcon(job)}
                                                    className="text-muted-foreground text-[14px]"
                                                />
                                                <span className="uppercase text-[10px] font-bold tracking-wider">{typeLabel}</span>
                                            </div>
                                        </td>
                                        <td className="px-4 py-3">
                                            <span className={cn(
                                                "inline-flex items-center gap-1.5 px-2 py-0.5 rounded text-[9px] font-bold uppercase tracking-wider border relative overflow-hidden transition-all",
                                                job.status === 'completed' ? "bg-primary/10 text-primary border-primary/20" :
                                                    isActiveJobStatus(job.status) ? "bg-primary/5 text-primary border-primary/50 shadow-[0_0_10px_rgba(25,230,100,0.2)] animate-pulse" :
                                                        (job.status === 'failed' || job.status === 'error') ? "bg-destructive/15 text-destructive-text border-destructive/30" :
                                                            job.status === 'warning' || job.status === 'queued_waiting_media' || job.status === 'waiting_for_drive' ? "bg-amber-500/15 text-amber-300 border-amber-500/30" :
                                                                job.status === 'queued' ? "bg-primary/5 text-primary/70 border-primary/20" :
                                                                    "bg-muted/10 text-muted-foreground border-muted/20"
                                            )}>
                                                {isActiveJobStatus(job.status) && (
                                                    <span className="absolute inset-0 border-2 border-primary/40 rounded animate-pulse"></span>
                                                )}
                                                <span className="size-1 rounded-full"
                                                    style={{
                                                        backgroundColor:
                                                            job.status === 'completed' ? 'var(--color-primary)' :
                                                                isActiveJobStatus(job.status) ? 'var(--color-primary)' :
                                                                    (job.status === 'failed' || job.status === 'error') ? 'var(--color-destructive)' :
                                                                        job.status === 'warning' || job.status === 'queued_waiting_media' || job.status === 'waiting_for_drive' ? 'var(--color-warning)' :
                                                                            'var(--color-muted-foreground)'
                                                    }}
                                                ></span>
                                                {job.status ? job.status.replace(/_/g, ' ') : ''}
                                            </span>
                                        </td>
                                        <td className="px-4 py-3 font-mono text-muted-foreground">
                                            <div>{display.label}</div>
                                            {isActiveJobStatus(job.status) && job.status_message && (
                                                <div className="text-[9px] text-[#a1a1aa] truncate max-w-[180px]" title={job.status_message}>
                                                    {job.status_message}
                                                </div>
                                            )}
                                        </td>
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
                onUnload={selectedTape?.location_type === 'drive' ? async () => {
                    const driveNum = Number(selectedTape.drive_id ?? selectedTape.slot_number ?? 0);
                    const res = await api.unloadTape(driveNum);
                    if (res.success) {
                        showToast(`Unloaded ${selectedTape.barcode}`, 'success');
                        setSelectedTape(null);
                        await fetchDashboardData(true);
                    } else {
                        showToast(res.error || 'Failed to unload tape', 'error');
                    }
                } : undefined}
                onLock={(barcode) => {
                    setConfirmModal({
                        isOpen: true,
                        title: 'Apply Permanent WORM Lock',
                        message: `Permanently WORM-lock cartridge ${barcode}? This action cannot be undone.`,
                        variant: 'danger',
                        onConfirm: async () => {
                            const res = await api.post(`/api/tapes/${encodeURIComponent(barcode)}/lock`, { confirm: true });
                            if (res.success) {
                                showToast(`WORM lock applied to ${barcode}`, 'success');
                                await fetchDashboardData(true);
                            } else {
                                showToast(res.error || 'Failed to apply WORM lock', 'error');
                            }
                        }
                    });
                }}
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
                                        isBulk: true,
                                        barcodes: [...selectedBarcodes],
                                        wormLocked: false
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

            <EraseTapeModal
                isOpen={eraseModal.isOpen}
                onClose={() => setEraseModal(prev => ({ ...prev, isOpen: false }))}
                barcode={eraseModal.barcode}
                barcodes={eraseModal.barcodes}
                isBulk={eraseModal.isBulk}
                drive={eraseModal.drive}
                wormLocked={eraseModal.wormLocked}
                onSuccess={() => {
                    if (eraseModal.isBulk) {
                        setSelectedBarcodes([]);
                    }
                    void fetchDashboardData(true);
                }}
            />
        </div>
    );
}

function cn(...inputs: Array<string | false | null | undefined>) {
    return inputs.filter(Boolean).join(' ');
}
