import { useState, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { Tape, api } from "@/lib/api";
import { formatLocalTimestamp, formatStorageBytes } from "@/lib/format";
import { isCleaningTape } from "@/lib/media";
import { cn } from "@/lib/utils";
import { useDemoMode } from "@/lib/demoModeData";
import { useAuth } from "@/contexts/authStore";
import { AppIcon } from "@/components/ui/AppIcon";
import ConfirmationModal from "@/components/ui/ConfirmationModal";
import EraseTapeModal from "@/components/tapes/EraseTapeModal";
import { useToast } from "@/contexts/toastStore";

function useSafeAuthUser() {
    try {
        return useAuth()?.user ?? null;
    } catch {
        return null;
    }
}

interface ContextPanelProps {
    tape: Tape | null;
    isOpen: boolean;
    onClose: () => void;
    onRestore?: () => void;
    onInitialize?: (barcode: string) => void;
    onUnload?: () => void;
    onLock?: (barcode: string) => void;
    onExport?: (barcode: string) => void;
    mailSlotAvailable?: boolean;
    showViewAction?: boolean;
}

const MOCK_MANIFEST = [
    { name: 'financial_report_2023.pdf', size: '4.2MB', icon: 'description' },
    { name: 'project_backup.tar.gz', size: '1.8GB', icon: 'folder_zip' },
    { name: 'database_dump.sql', size: '256MB', icon: 'database' },
    { name: 'media_archive_01.mov', size: '12.4GB', icon: 'movie' },
    { name: 'logs_2023_q4.zip', size: '89MB', icon: 'folder_zip' },
];

interface ManifestItem {
    name: string
    size: string
    icon: string
}

interface ManifestApiFile {
    filename?: string
    file_name?: string
    name?: string
    file_path?: string
    size_readable?: string
    size?: number
    file_size?: number
}

interface TapeAlertItem {
    alert_name?: string
    severity?: string
    message?: string
    created_at?: string
}

type ExtendedTape = Tape & {
    drive_source_slot?: number | string
    is_cleaning?: boolean
    cleaning_lives?: number | string
    trust?: string
}

export function ContextPanel({
    tape,
    isOpen,
    onClose,
    onRestore,
    onInitialize,
    onUnload,
    onLock,
    onExport,
    mailSlotAvailable = false,
    showViewAction = false
}: ContextPanelProps) {
    const navigate = useNavigate();
    const { isDemoMode } = useDemoMode();
    const [manifest, setManifest] = useState<ManifestItem[]>([]);
    const [manifestLoading, setManifestLoading] = useState(false);
    const [alerts, setAlerts] = useState<TapeAlertItem[]>([]);
    const [alertsLoading, setAlertsLoading] = useState(false);
    const [manifestError, setManifestError] = useState<string | null>(null);
    const [alertsError, setAlertsError] = useState<string | null>(null);
    const [activeTab, setActiveTab] = useState<'manifest' | 'health'>('manifest');
    const { showToast } = useToast();
    const authUser = useSafeAuthUser();
    const isAdmin = authUser?.role === 'admin';
    const [eraseOpen, setEraseOpen] = useState(false);
    const [forceUnloadOpen, setForceUnloadOpen] = useState(false);
    const [forceUnloading, setForceUnloading] = useState(false);
    const tapeDetails = tape as ExtendedTape | null;

    const formatBytes = (bytes: number | undefined) => {
        if (bytes === undefined || bytes === null) return "Unknown";
        return formatStorageBytes(bytes);
    };

    useEffect(() => {
        if (!isOpen || !tape) return;
        const handleEsc = (e: KeyboardEvent) => {
            if (e.key === 'Escape' && !eraseOpen && !forceUnloadOpen) {
                onClose();
            }
        };
        document.addEventListener('keydown', handleEsc);
        return () => document.removeEventListener('keydown', handleEsc);
    }, [isOpen, tape, eraseOpen, forceUnloadOpen, onClose]);

    // Fetch manifest when tape changes
    useEffect(() => {
        if (!tape || !isOpen) {
            setManifest([]);
            return;
        }

        // Don't fetch manifest for cleaning media
        if (tape.is_cleaning_tape || tape.barcode.startsWith('CLN')) {
            setManifest([]);
            return;
        }

        const fetchManifest = async () => {
            if (isDemoMode) {
                setManifest(MOCK_MANIFEST);
                return;
            }

            setManifestLoading(true);
            try {
                const res = await api.getTapeManifest(tape.barcode);
                if (res.success && res.data) {
                    // Check if the backend identified it as cleaning media in the response
                    if (res.data.manifest?.is_cleaning_media) {
                        setManifest([]);
                        return;
                    }

                    setManifest((res.data.manifest?.files || []).map((f: ManifestApiFile) => ({
                        name: f.filename || f.file_name || f.name || f.file_path || 'Unknown',
                        size: f.size_readable || (f.size ? `${(f.size / (1024 * 1024)).toFixed(1)}MB` : (f.file_size ? `${(f.file_size / (1024 * 1024)).toFixed(1)}MB` : '0B')),
                        icon: (f.filename || f.file_name || '')?.endsWith('.pdf') ? 'description' :
                            (f.filename || f.file_name || '')?.endsWith('.sql') ? 'database' :
                                (f.filename || f.file_name || '')?.match(/\.(zip|tar|gz)$/) ? 'folder_zip' :
                                    (f.filename || f.file_name || '')?.match(/\.(mov|mp4|mkv)$/) ? 'movie' : 'insert_drive_file'
                    })));
                } else {
                    setManifest([]);
                    setManifestError(res.error || 'Failed to load tape manifest');
                }
            } catch (err) {
                setManifest([]);
                setManifestError(err instanceof Error ? err.message : 'Failed to load tape manifest');
            } finally {
                setManifestLoading(false);
            }
        };
        void fetchManifest();
    }, [tape, isOpen, isDemoMode]);

    // Fetch alerts
    useEffect(() => {
        if (!tape || !isOpen || activeTab !== 'health') return;

        const fetchAlerts = async () => {
            if (isDemoMode) {
                setAlerts([
                    { alert_name: 'Media Life Warning', severity: 'warning', message: 'Media has reached 80% of its rated life.', created_at: new Date().toISOString() },
                    { alert_name: 'Read Error Correction', severity: 'info', message: 'Substantial correction used during read.', created_at: new Date(Date.now() - 86400000).toISOString() }
                ]);
                return;
            }

            setAlertsLoading(true);
            try {
                const res = await api.getTapeAlerts(tape.barcode);
                if (res.success && res.data) {
                    setAlerts(res.data.alerts || []);
                    setAlertsError(null);
                } else {
                    setAlerts([]);
                    setAlertsError(res.error || 'Failed to load tape alerts');
                }
            } catch (err) {
                setAlerts([]);
                setAlertsError(err instanceof Error ? err.message : 'Failed to load tape alerts');
            } finally {
                setAlertsLoading(false);
            }
        };

        void fetchAlerts();
    }, [tape, isOpen, activeTab, isDemoMode]);

    const handleExportManifest = () => {
        if (manifest.length === 0 || !tape) return;

        const escapeCsv = (value: unknown) => {
            const str = String(value ?? '');
            const safe = /^[=+\-@\t\r]/.test(str) ? `'${str}` : str;
            return `"${safe.replace(/"/g, '""')}"`;
        };
        const headers = ["Filename", "Size"];
        const rows = manifest.map(f => [f.name, f.size]);
        const csvContent = [headers, ...rows].map(row => row.map(escapeCsv).join(",")).join("\n");

        const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.setAttribute("href", url);
        link.setAttribute("download", `manifest_${tape.barcode}.csv`);
        link.style.visibility = 'hidden';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
    };

    if (!tape) return null;

    // Helper to get consistent location string
    const locationStr = tape.location_type === 'drive'
        ? `Drive ${tape.drive_id ?? tape.slot_number ?? 0}`
        : `Slot ${String(tape.slot_number ?? 0).padStart(3, '0')}`;

    return (
        <div
            role="dialog"
            aria-modal="true"
            aria-label={`Tape Intelligence for ${tape.barcode}`}
            className={cn(
                "fixed inset-y-0 right-0 w-full sm:w-[400px] bg-[#121214] border-l border-[#27272a] z-50 transition-transform duration-300 ease-in-out shadow-2xl flex flex-col transform",
                isOpen ? "translate-x-0" : "translate-x-full"
            )}
        >
            <div className="flex h-16 shrink-0 items-center justify-between border-b border-[#27272a] px-6 bg-[#18181b]/50">
                <h2 className="text-[10px] font-bold text-white uppercase tracking-[0.2em] flex items-center gap-2">
                    <AppIcon name="analytics" className="text-primary text-base" />
                    Tape Intelligence
                </h2>
                <button type="button" aria-label="Close tape panel" onClick={onClose} className="text-[#a1a1aa] hover:text-white transition-colors">
                    <AppIcon name="close" className="text-lg" />
                </button>
            </div>

            <div className="flex-1 overflow-y-auto p-6 custom-scrollbar">
                {/* Summary Header */}
                <div className="mb-6 rounded border border-[#27272a] bg-[#09090b] p-4 relative overflow-hidden group">
                    <div className="absolute -right-6 -top-6 h-24 w-24 rounded-full bg-primary/5 blur-xl group-hover:bg-primary/10 transition-colors"></div>
                    <div className="flex justify-between items-start mb-2 relative z-10">
                        <div>
                            <div className="text-[9px] uppercase text-[#a1a1aa] font-mono font-bold tracking-widest mb-1">Archive ID</div>
                            <div className="text-xl font-bold text-primary font-mono tracking-tighter uppercase">{tape.barcode}</div>
                        </div>
                        <div className="h-10 w-10 min-w-10 rounded bg-[#18181b] flex items-center justify-center text-primary border border-primary/20 shadow-glow">
                            <AppIcon name="qr_code_2" className="text-xl" />
                        </div>
                    </div>
                    <div className="flex justify-between items-end mb-4 relative z-10">
                        <div className="text-[10px] text-[#e4e4e7] font-bold uppercase tracking-wider">
                            {isCleaningTape(tape) ? 'Cleaning Medium' : (tape.alias || 'No Alias')}
                        </div>
                        {Boolean(tape.worm_lock) && (
                            <div className="flex items-center gap-1.5 px-2 py-0.5 bg-primary/10 border border-primary/20 rounded text-primary text-[8px] font-bold uppercase tracking-widest animate-pulse">
                                <AppIcon name="lock" className="text-[10px]" />
                                WORM LOCKED
                            </div>
                        )}
                    </div>
                    <div className="grid grid-cols-2 gap-4 border-t border-[#27272a] pt-4 relative z-10">
                        <div>
                            <div className="text-[9px] text-[#a1a1aa] uppercase font-mono font-bold tracking-widest">State</div>
                            <div className={cn(
                                "text-[10px] font-bold uppercase tracking-wider flex items-center gap-1.5 mt-1",
                                tape.location_type === 'drive' ? "text-primary" : (
                                    String(tape.status).toLowerCase() === 'offline' ? "text-white" :
                                        (tape.status === 'in_use' || String(tape.status) === 'Busy') ? "text-warning" : "text-primary"
                                )
                            )}>
                                <div className={cn(
                                    "size-1.5 rounded-full animate-pulse",
                                    tape.location_type === 'drive' ? "bg-primary" : (
                                        String(tape.status).toLowerCase() === 'offline' ? "bg-white/50" :
                                            (tape.status === 'in_use' || String(tape.status) === 'Busy') ? "bg-warning" : "bg-primary"
                                    )
                                )}></div>
                                <span className={tape.location_type === 'drive' ? 'text-primary' : ''}>
                                    {tape.location_type === 'drive' ? `Drive ${tape.drive_id || tapeDetails?.drive_source_slot || 0}` : tape.status}
                                </span>
                            </div>
                        </div>
                        <div>
                            <div className="text-[9px] text-[#a1a1aa] uppercase font-mono font-bold tracking-widest">Position</div>
                            <div className="text-[10px] font-bold text-white uppercase tracking-wider font-mono mt-1">{locationStr}</div>
                        </div>
                    </div>
                </div>

                {/* Quick Actions (Eject / Admin Force-Unload) */}
                {tape.location_type === 'drive' && (
                    <div className="grid grid-cols-1 gap-2 mb-6">
                        <button
                            onClick={onUnload}
                            disabled={!onUnload}
                            className="flex items-center justify-center gap-2 rounded border border-primary/30 bg-primary/5 p-3 hover:bg-primary/10 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
                            title="Eject tape from drive"
                        >
                            <AppIcon name="eject" className="text-sm text-primary" />
                            <span className="text-[10px] font-bold uppercase tracking-wider text-primary">Eject</span>
                        </button>
                        {isAdmin && (
                            <button
                                type="button"
                                disabled={forceUnloading}
                                onClick={() => setForceUnloadOpen(true)}
                                className="flex items-center justify-center gap-2 rounded border border-destructive/40 bg-destructive/10 p-2.5 hover:bg-destructive/20 disabled:opacity-50 transition-colors text-destructive-text"
                                title="Force unload stuck media from drive back to storage slot"
                            >
                                <AppIcon name="warning" className="text-sm" />
                                <span className="text-[10px] font-bold uppercase tracking-wider">
                                    {forceUnloading ? 'Force Unloading...' : 'Force Unload (Admin)'}
                                </span>
                            </button>
                        )}
                    </div>
                )}

                {onLock && !tape.worm_lock && !tape.is_cleaning_tape && !tapeDetails?.is_cleaning && (
                    <div className="mb-6">
                        <button
                            onClick={() => onLock(tape.barcode)}
                            className="w-full flex items-center justify-center gap-2 rounded border border-primary/30 bg-primary/5 p-3 hover:bg-primary/10 transition-colors text-primary"
                        >
                            <AppIcon name="lock_open" className="text-sm" />
                            <span className="text-[10px] font-bold uppercase tracking-[0.15em]">Apply WORM Lock</span>
                        </button>
                        <p className="text-[8px] text-[#a1a1aa] mt-2 italic px-2">WARNING: WORM locks are permanent and prevent all data modification or erasure.</p>
                    </div>
                )}

                {/* Metadata Grid */}
                <div className="grid grid-cols-2 gap-3 mb-6">
                    {isCleaningTape(tape) ? [
                        {
                            label: 'Media Class',
                            value: 'CLEANING',
                            sub: 'Drive Maintenance',
                            color: 'text-amber-300'
                        },
                        {
                            label: 'Remaining Uses',
                            value: `${tape.cleaning_remaining_uses ?? tapeDetails?.cleaning_lives ?? '--'}`,
                            sub: (() => {
                                const rem = tape.cleaning_remaining_uses ?? tapeDetails?.cleaning_lives
                                if (rem === 0) return 'Exhausted'
                                if (typeof rem === 'number' && rem <= 5) return 'Replace soon'
                                return 'Cycles Remaining'
                            })(),
                            color: (() => {
                                const rem = tape.cleaning_remaining_uses ?? tapeDetails?.cleaning_lives
                                if (rem === 0) return 'text-red-400'
                                if (typeof rem === 'number' && rem <= 5) return 'text-amber-400'
                                return 'text-primary'
                            })()
                        },
                        {
                            label: 'Load History',
                            value: (tape.mount_count || 0) + ' Cycles',
                            sub: 'Lifetime',
                            color: 'text-white'
                        },
                        {
                            label: 'Data Capacity',
                            value: 'N/A',
                            sub: 'Non-Data Cartridge',
                            color: 'text-[#a1a1aa]'
                        },
                    ].map((m, i) => (
                        <div key={i} className="rounded border border-[#27272a] bg-[#18181b]/50 p-3">
                            <div className="text-[9px] text-[#a1a1aa] uppercase font-mono font-bold tracking-widest mb-1">{m.label}</div>
                            <div className={cn("text-lg font-bold font-mono tracking-tighter", m.color)}>{m.value}</div>
                            <div className="text-[9px] text-[#a1a1aa] font-bold uppercase tracking-wider mt-1">{m.sub}</div>
                        </div>
                    )) : [
                        {
                            label: 'Trust Status',
                            value: (tape.trust_status || tapeDetails?.trust || 'Unknown').toUpperCase(),
                            sub: 'Verification Level',
                            color: (tape.trust_status || tapeDetails?.trust) === 'trusted' ? 'text-primary' : (tape.trust_status || tapeDetails?.trust) === 'untrusted' ? 'text-destructive-text' : 'text-white'
                        },
                        {
                            label: 'Total Capacity',
                            value: formatBytes(tape.capacity_bytes),
                            sub: 'Tape Capacity',
                            color: 'text-white'
                        },
                        {
                            label: 'Load History',
                            value: (tape.mount_count || 0) + ' Cycles',
                            sub: 'Lifetime',
                            color: 'text-white'
                        },
                        {
                            label: 'Used Data',
                            value: formatBytes(tape.used_bytes),
                            sub: 'Occupied Stream',
                            color: 'text-primary'
                        },
                    ].map((m, i) => (
                        <div key={i} className="rounded border border-[#27272a] bg-[#18181b]/50 p-3">
                            <div className="text-[9px] text-[#a1a1aa] uppercase font-mono font-bold tracking-widest mb-1">{m.label}</div>
                            <div className={cn("text-lg font-bold font-mono tracking-tighter", m.color)}>{m.value}</div>
                            <div className="text-[9px] text-[#a1a1aa] font-bold uppercase tracking-wider mt-1">{m.sub}</div>
                        </div>
                    ))}
                </div>

                {/* Tab Switcher */}
                <div className="flex border-b border-[#27272a] mb-4">
                    <button
                        onClick={() => setActiveTab('manifest')}
                        className={cn(
                            "flex-1 py-2 text-[10px] font-bold uppercase tracking-widest transition-all border-b-2",
                            activeTab === 'manifest' ? "border-primary text-primary" : "border-transparent text-[#a1a1aa] hover:text-white"
                        )}
                    >
                        Object Manifest
                    </button>
                    <button
                        onClick={() => setActiveTab('health')}
                        className={cn(
                            "flex-1 py-2 text-[10px] font-bold uppercase tracking-widest transition-all border-b-2",
                            activeTab === 'health' ? "border-primary text-primary" : "border-transparent text-[#a1a1aa] hover:text-white"
                        )}
                    >
                        Hardware Health
                    </button>
                </div>

                {activeTab === 'manifest' ? (
                    <>
                        <div className="flex items-center justify-between mb-3 px-1 gap-2">
                            <h3 className="text-[10px] font-bold text-white uppercase tracking-[0.15em]">Object Manifest</h3>
                            <div className="flex items-center gap-3">
                                <button
                                    type="button"
                                    onClick={async () => {
                                        const res = await api.downloadTapeManifestPdf(tape.barcode);
                                        if (!res.success) showToast(res.error || 'PDF download failed', 'error');
                                    }}
                                    disabled={isCleaningTape(tape)}
                                    className="text-[9px] font-bold text-primary uppercase tracking-wider hover:underline disabled:opacity-30 disabled:no-underline"
                                >
                                    PDF
                                </button>
                                <button
                                    type="button"
                                    onClick={async () => {
                                        const res = await api.downloadTapeManifestCsv(tape.barcode);
                                        if (!res.success) {
                                            if (manifest.length > 0) handleExportManifest();
                                            else showToast(res.error || 'CSV download failed', 'error');
                                        }
                                    }}
                                    disabled={isCleaningTape(tape)}
                                    className="text-[9px] font-bold text-primary uppercase tracking-wider hover:underline disabled:opacity-30 disabled:no-underline"
                                >
                                    Export .CSV
                                </button>
                            </div>
                        </div>
                        <div className="rounded overflow-hidden border border-[#27272a] bg-[#09090b]">
                            <div className="bg-[#18181b] px-3 py-2 border-b border-[#27272a] flex justify-between items-center">
                                <div className="text-[9px] font-mono text-[#a1a1aa] truncate uppercase">
                                    {`/root/archive/${tape.barcode}`}
                                </div>
                                <AppIcon name="folder_open" className="text-[#a1a1aa] text-sm" />
                            </div>
                            <div className="max-h-64 overflow-y-auto custom-scrollbar">
                                {manifestLoading ? (
                                    <div className="p-4 flex justify-center">
                                        <div className="size-4 border-2 border-primary/20 border-t-primary rounded-full animate-spin"></div>
                                    </div>
                                ) : manifestError ? (
                                    <div className="p-4 text-center text-[10px] text-destructive-text font-mono">
                                        {manifestError}
                                    </div>
                                ) : manifest.length === 0 ? (
                                    <div className="p-4 text-center text-[10px] text-[#a1a1aa] uppercase tracking-wider">
                                        {tape.is_cleaning_tape ? 'No Objects (Cleaning Medium)' : 'No objects found'}
                                    </div>
                                ) : (
                                    manifest.map((file, i) => (
                                        <div key={file.name + i} className="px-3 py-2.5 flex items-center justify-between hover:bg-white/5 border-b border-[#27272a]/50 last:border-0 transition-colors">
                                            <div className="flex items-center gap-3 overflow-hidden">
                                                <AppIcon name={file.icon} className="text-[#a1a1aa] text-[16px]" />
                                                <span className="text-[10px] text-[#e4e4e7] font-mono truncate">{file.name}</span>
                                            </div>
                                            <span className="text-[9px] text-[#a1a1aa] font-mono uppercase tracking-widest ml-2">{file.size}</span>
                                        </div>
                                    ))
                                )}
                            </div>
                        </div>
                    </>
                ) : (
                    <>
                        <div className="flex items-center justify-between mb-3 px-1">
                            <h3 className="text-[10px] font-bold text-white uppercase tracking-[0.15em]">Predictive Reliability</h3>
                            <div className="text-[9px] font-mono text-primary uppercase tracking-widest">Live_Bus_Polling</div>
                        </div>
                        <div className="rounded overflow-hidden border border-[#27272a] bg-[#09090b]">
                            <div className="bg-[#18181b] px-3 py-2 border-b border-[#27272a] flex justify-between items-center">
                                <div className="text-[9px] font-mono text-[#a1a1aa] truncate uppercase">
                                    TapeAlerts (LTO-SPEC 0x2E)
                                </div>
                                <AppIcon name="monitor_heart" className="text-[#a1a1aa] text-sm" />
                            </div>
                            <div className="max-h-64 overflow-y-auto custom-scrollbar">
                                {alertsLoading ? (
                                    <div className="p-4 flex justify-center">
                                        <div className="size-4 border-2 border-primary/20 border-t-primary rounded-full animate-spin"></div>
                                    </div>
                                ) : alertsError ? (
                                    <div className="p-4 text-center text-[10px] text-destructive-text font-mono">
                                        {alertsError}
                                    </div>
                                ) : alerts.length === 0 ? (
                                    <div className="p-8 text-center">
                                        <div className="flex justify-center mb-3">
                                            <div className="size-10 rounded-full bg-primary/5 flex items-center justify-center border border-primary/10">
                                                <AppIcon name="check_circle" className="text-primary text-xl" />
                                            </div>
                                        </div>
                                        <div className="text-[10px] text-white font-bold uppercase tracking-wider mb-1">Hardware Nominal</div>
                                        <div className="text-[9px] text-[#a1a1aa] uppercase tracking-widest leading-loose">No critical or warning alerts detected on this medium.</div>
                                    </div>
                                ) : (
                                    alerts.map((alert, i) => (
                                        <div key={i} className="px-4 py-3 border-b border-[#27272a]/50 last:border-0 hover:bg-white/5 transition-colors">
                                            <div className="flex items-start gap-3">
                                                <div className={cn(
                                                    "mt-0.5",
                                                    alert.severity === 'critical' ? "text-destructive" :
                                                        alert.severity === 'warning' ? "text-warning" : "text-[#a1a1aa]"
                                                )}>
                                                    <AppIcon
                                                        name={alert.severity === 'critical' ? 'report' : alert.severity === 'warning' ? 'warning' : 'info'}
                                                        className="text-lg"
                                                    />
                                                </div>
                                                <div className="flex-1">
                                                    <div className="flex justify-between items-start">
                                                        <div className="text-[10px] font-bold text-white uppercase tracking-tight">{alert.alert_name}</div>
                                                        <div className="text-[9px] font-mono text-[#a1a1aa]">
                                                            {formatLocalTimestamp(alert.created_at)}
                                                        </div>
                                                    </div>
                                                    <div className="text-[9px] text-[#a1a1aa] leading-relaxed mt-1">{alert.message}</div>
                                                </div>
                                            </div>
                                        </div>
                                    ))
                                )}
                            </div>
                        </div>
                    </>
                )}

                {/* Action Stack */}
                <div className="mt-8 flex flex-col gap-3">
                    {showViewAction && (
                        <button
                            type="button"
                            onClick={() => navigate(`/tapes?barcode=${encodeURIComponent(tape.barcode)}`)}
                            className="w-full py-3 bg-[#27272a] hover:bg-[#3f3f46] text-white text-[10px] font-bold uppercase tracking-wider rounded transition-all flex items-center justify-center gap-2"
                        >
                            <AppIcon name="visibility" className="text-sm" />
                            View in Tapes Page
                        </button>
                    )}

                    {onExport && mailSlotAvailable && tape.location_type !== 'drive' && (
                        <button
                            onClick={() => onExport(tape.barcode)}
                            className="w-full flex items-center justify-center gap-2 rounded border border-primary/30 bg-primary/5 p-3 hover:bg-primary/10 transition-colors text-primary"
                        >
                            <AppIcon name="move_up" className="text-sm" />
                            <span className="text-[10px] font-bold uppercase tracking-[0.15em]">Export to Mail Slot</span>
                        </button>
                    )}

                    {onInitialize && !tape.is_cleaning_tape && (
                        <button
                            type="button"
                            onClick={() => onInitialize(tape.barcode)}
                            className="w-full rounded bg-transparent border border-primary/40 px-4 py-3 text-[10px] font-bold text-primary uppercase tracking-[0.2em] hover:bg-primary/10 hover:border-primary transition-all flex items-center justify-center gap-2"
                        >
                            <AppIcon name="album" className="text-sm" />
                            Initialize Tape
                        </button>
                    )}

                    {onRestore && !tape.is_cleaning_tape && (
                        <button
                            type="button"
                            onClick={onRestore}
                            className="w-full rounded bg-primary/10 border border-primary/40 px-4 py-3 text-[10px] font-bold text-primary uppercase tracking-[0.2em] hover:bg-primary/20 transition-all flex items-center justify-center gap-2"
                        >
                            <AppIcon name="restore" className="text-sm" />
                            Restore from Tape
                        </button>
                    )}

                    {!tape.is_cleaning_tape && (
                        <button
                            type="button"
                            disabled={Boolean(tape.worm_lock)}
                            title={tape.worm_lock ? 'Tape is WORM-locked and cannot be erased or formatted' : undefined}
                            onClick={() => setEraseOpen(true)}
                            className="w-full rounded bg-transparent border border-destructive/30 px-4 py-3 text-[10px] font-bold text-destructive uppercase tracking-[0.2em] hover:bg-destructive/10 hover:border-destructive transition-all mt-2 flex items-center justify-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed"
                        >
                            <AppIcon name="format_underlined" className="text-sm" />
                            {tape.worm_lock ? 'WORM Locked (Erase Disabled)' : 'Erase / Format'}
                        </button>
                    )}
                </div>
            </div>

            <EraseTapeModal
                isOpen={eraseOpen && !!tape}
                onClose={() => setEraseOpen(false)}
                barcode={tape?.barcode || ''}
                drive={tape?.location_type === 'drive' && !Number.isNaN(Number(tape.drive_id)) ? Number(tape.drive_id) : 0}
                wormLocked={Boolean(tape?.worm_lock)}
            />

            <ConfirmationModal
                isOpen={forceUnloadOpen}
                onClose={() => setForceUnloadOpen(false)}
                onConfirm={async () => {
                    const parsedDrive = Number(tape?.drive_id ?? 0);
                    const driveNum = Number.isNaN(parsedDrive) ? 0 : parsedDrive;
                    setForceUnloading(true);
                    try {
                        const res = await api.forceUnloadTape(driveNum);
                        if (res.success) {
                            showToast(`Force unload started for Drive ${driveNum} (JOB-${res.data?.job_id ?? ''})`, 'success');
                        } else {
                            showToast(res.error || 'Force unload failed', 'error');
                        }
                    } catch (err) {
                        showToast(err instanceof Error ? err.message : 'Force unload failed', 'error');
                    } finally {
                        setForceUnloading(false);
                    }
                }}
                title="Admin Force Unload"
                message={`Force-unload cartridge ${tape.barcode} from Drive ${tape.drive_id ?? 0} directly to a storage slot? Use only when normal unmount fails and no active I/O is running.`}
                variant="danger"
                confirmText="Force Unload"
            />
        </div>
    );
}

// Add this CSS to your globals or component:
// .custom-scrollbar::-webkit-scrollbar { width: 4px; }
// .custom-scrollbar::-webkit-scrollbar-track { bg: #09090b; }
// .custom-scrollbar::-webkit-scrollbar-thumb { bg: #27272a; rounded: 4px; }
