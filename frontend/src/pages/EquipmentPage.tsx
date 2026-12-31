import { useState, useEffect } from "react"
import { useNavigate } from "react-router-dom"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"
import { useDemoMode } from "@/lib/demoModeData"
import { useAuth } from "@/contexts/authStore"
import { useToast } from "@/contexts/toastStore"

function useSafeAuthUser() {
    try {
        return useAuth()?.user ?? null
    } catch {
        return null
    }
}
import ConfirmationModal from "@/components/ui/ConfirmationModal"
import { ErrorState } from "@/components/ui/ErrorState"
import { EmptyState } from "@/components/ui/EmptyState"
import { CassetteTape, HardDrive, Server } from "lucide-react"
import LibrarySelector from "@/components/LibrarySelector"
import { ContextPanel } from "@/components/ContextPanel"
import CalibrationWizard from "@/components/CalibrationWizard"
import ExternalMediaPanel from "@/components/equipment/ExternalMediaPanel"
import { Modal } from "@/components/ui/Modal"
import { AppIcon } from "@/components/ui/AppIcon"

const MOCK_EQUIPMENT = {
    drives: [
        { id: 'DRV-01', type: 'LTO-8 SAS', status: 'Online', activity: 'Writing', speed: '285 MB/s', tape: 'LTO-8-0042', health: 98 },
        { id: 'DRV-02', type: 'LTO-8 SAS', status: 'Online', activity: 'Idle', speed: '0 MB/s', tape: 'None', health: 100 },
        { id: 'DRV-03', type: 'LTO-7 SAS', status: 'Offline', activity: 'Disabled', speed: '0 MB/s', tape: 'None', health: 85 },
    ],
    libraries: [
        { id: 'LIB-01', name: 'Quantum Scalable', status: 'Ready', slots: '24 / 40', drives: 2 },
    ]
};

interface DriveCardItem {
    id: string
    driveIndex?: number
    type: string
    status: string
    readiness?: string
    activity: string
    speed: string
    tape: string
    cleaningNeeded?: boolean
    health: number | null
    predStatus?: string
    alertTotal?: number
    alertCritical?: number
    alertWarning?: number
}

interface LibraryCardItem {
    id: string
    name: string
    status: string
    slots: string
    drives: number
}

interface PredictiveDriveHealthEntry {
    score?: number
    status?: string
    alert_stats?: {
        total?: number
        critical?: number
        warning?: number
    }
}

export default function EquipmentPage() {
    const navigate = useNavigate();
    const { isDemoMode } = useDemoMode();
    const authUser = useSafeAuthUser();
    const isAdmin = authUser?.role === 'admin';
    const { showToast } = useToast();
    const [drives, setDrives] = useState<DriveCardItem[]>(isDemoMode ? MOCK_EQUIPMENT.drives : []);
    const [libraries, setLibraries] = useState<LibraryCardItem[]>(isDemoMode ? MOCK_EQUIPMENT.libraries : []);
    const [loading, setLoading] = useState(!isDemoMode);
    const [error, setError] = useState<string | null>(null);
    const [scanning, setScanning] = useState(false);
    const [unmountingDrive, setUnmountingDrive] = useState<string | null>(null);
    const [releaseBlocks, setReleaseBlocks] = useState<Record<string, { drive?: number; barcode?: string | null; last_confirmed_step?: string; error?: string; next_action?: string }>>({});
    const [clearingDrive, setClearingDrive] = useState<number | null>(null);

    const isDriveBusy = (drive: DriveCardItem) => {
        const readiness = String(drive.readiness || '').toLowerCase();
        return drive.activity === 'Working' || readiness === 'busy' || readiness === 'writing' || readiness === 'reading';
    };

    const anyDriveBusy = drives.some(isDriveBusy) || Object.keys(releaseBlocks).length > 0;

    const [confirmModal, setConfirmModal] = useState<{
        isOpen: boolean;
        driveId: string | null;
        tape: string | null;
        type: 'unmount' | 'lock' | 'force_unload';
    }>({
        isOpen: false,
        driveId: null,
        tape: null,
        type: 'unmount'
    });

    const [selectedTape, setSelectedTape] = useState<Parameters<typeof ContextPanel>[0]['tape']>(null);
    const [panelOpen, setPanelOpen] = useState(false);
    const [calibrationOpen, setCalibrationOpen] = useState(false);
    const [maintenanceActive, setMaintenanceActive] = useState(false);
    const [recoverModalOpen, setRecoverModalOpen] = useState(false);
    const [recoverConfirmText, setRecoverConfirmText] = useState('');
    const [recovering, setRecovering] = useState(false);
    const [reconcilingAll, setReconcilingAll] = useState(false);
    const [reconcileSummary, setReconcileSummary] = useState<{
        db_only: Array<{ barcode: string }>;
        library_only: Array<{ barcode: string; library_slot?: number | null }>;
        slot_mismatch: Array<{ barcode: string; db_slot?: number | null; library_slot?: number | null }>;
    } | null>(null);

    useEffect(() => {
        if (isDemoMode) {
            queueMicrotask(() => {
                setDrives(MOCK_EQUIPMENT.drives);
                setLibraries(MOCK_EQUIPMENT.libraries);
                setLoading(false);
            });
            return;
        }

        let cancelled = false;
        let inFlight = false;
        let isInitial = true;
        const fetchData = async () => {
            if (inFlight || cancelled) return;
            inFlight = true;
            if (isInitial) {
                setLoading(true);
                isInitial = false;
            }
            try {
            const recPromise = typeof api.getLibraryReconciliation === 'function'
                ? api.getLibraryReconciliation().catch(() => ({ success: false as const, data: undefined }))
                : Promise.resolve({ success: false as const, data: undefined });
            const [driveRes, statsRes, predRes, recRes] = await Promise.all([
                api.getDriveHealth(),
                api.getSystemStats(),
                api.getPredictiveDriveHealth(),
                recPromise,
            ]);
            if (cancelled) return;
            if (recRes.success && recRes.data?.reconciliation?.drive_release_blocks) {
                setReleaseBlocks(recRes.data.reconciliation.drive_release_blocks);
            } else {
                setReleaseBlocks({});
            }
            if (typeof api.getMaintenanceActive === 'function') {
                api.getMaintenanceActive()
                    .then((mRes) => setMaintenanceActive(Boolean(mRes.success && mRes.data?.active)))
                    .catch(() => setMaintenanceActive(false));
            }

            const predRaw = predRes.success ? (predRes.data as unknown as { data?: Record<string, PredictiveDriveHealthEntry> } | Record<string, PredictiveDriveHealthEntry> | undefined) : undefined;
            const predMap: Record<string, PredictiveDriveHealthEntry> = predRaw
                ? (('data' in predRaw && predRaw.data ? predRaw.data : predRaw) as Record<string, PredictiveDriveHealthEntry>)
                : {};

            if (driveRes.success && driveRes.data) {
                const rawDrives = Array.isArray(driveRes.data.drives) ? driveRes.data.drives : [];
                setDrives(rawDrives.map((d, idx) => {
                    const pred = predMap[String(d.id ?? idx)] || predMap[String(idx)];
                    const score = typeof pred?.score === 'number' ? pred.score : null;
                    const alertTotal = pred?.alert_stats?.total ?? 0;
                    const predStatus = pred?.status || 'unknown';
                    return {
                        id: String(d.id ?? idx),
                        driveIndex: idx,
                        type: d.type || 'LTO-8 SAS',
                        status: ['idle', 'busy', 'in_use', 'reading', 'writing'].includes(d.status)
                            ? 'Online'
                            : d.status === 'error'
                              ? 'Error'
                              : 'Offline',
                        readiness: d.status || 'idle',
                        activity: ['busy', 'reading', 'writing'].includes(d.status)
                            ? 'Working'
                            : d.status === 'in_use'
                              ? 'Loaded'
                              : 'Idle',
                        speed: ['busy', 'reading', 'writing'].includes(d.status) ? 'Active I/O' : '0 MB/s',
                        tape: d.current_tape || 'None',
                        cleaningNeeded: Boolean(d.cleaning_needed),
                        health: score,
                        predStatus,
                        alertTotal,
                        alertCritical: pred?.alert_stats?.critical ?? 0,
                        alertWarning: pred?.alert_stats?.warning ?? 0,
                    };
                }));
                setError(null);
            } else {
                setError(driveRes.error || 'Failed to sync with hardware controller');
            }

            if (statsRes.success && statsRes.data) {
                const statsWithLibrary = statsRes.data as unknown as { library_info?: { drive_only?: boolean; name?: string }; tapes_online: number; total_slots: number };
                const libInfo = statsWithLibrary.library_info;
                const isDriveOnly = Boolean(libInfo?.drive_only);
                setLibraries([{
                    id: isDriveOnly ? 'DRIVE-ONLY' : 'LIB-DEFAULT',
                    name: isDriveOnly ? 'Standalone Drive' : (libInfo?.name || 'Integrated Library'),
                    status: 'Active',
                    slots: isDriveOnly ? '0 / 0' : `${statsRes.data.tapes_online} / ${statsRes.data.total_slots}`,
                    drives: driveRes.data?.drives.length || 0
                }]);
            }
            setLoading(false);
            } finally {
                inFlight = false;
            }
        };

        void fetchData();
        const interval = setInterval(() => {
            void fetchData();
        }, 30000);
        return () => {
            cancelled = true;
            clearInterval(interval);
        };
    }, [isDemoMode]);

    const handleRescan = async () => {
        if (scanning || anyDriveBusy) {
            if (anyDriveBusy) {
                showToast('Cannot rescan bus while drives are busy or have unresolved release blocks', 'warning');
            }
            return;
        }
        setScanning(true);
        try {
            const res = await api.scanLibrary('fast');
            if (!res.success) {
                showToast(res.error || 'Library rescan failed', 'error');
            } else {
                showToast('Library bus rescan complete', 'success');
            }
        } catch (err) {
            showToast(err instanceof Error ? err.message : 'Library rescan failed', 'error');
        } finally {
            setScanning(false);
        }
    };

    const handleLockTape = async (barcode: string) => {
        // Default to 10 year retention for simplified appliance feel
        const defaultExpiry = new Date();
        defaultExpiry.setFullYear(defaultExpiry.getFullYear() + 10);

        const res = await api.lockTape(barcode, defaultExpiry.toISOString());
        if (res.success) {
            // Refresh detailed view if open
            if (selectedTape && selectedTape.barcode === barcode) {
                const updated = await api.getTapeDetails(barcode);
                if (updated.success && updated.data) setSelectedTape(updated.data.tape);
            }
        } else {
            showToast('Failed to lock tape: ' + res.error, 'error');
        }
    };

    const handleUnmount = async (driveId: string | number) => {
        const idx = drives.findIndex(d => String(d.id) === String(driveId));
        const drive = idx !== -1 ? drives[idx] : undefined;
        if (drive && isDriveBusy(drive)) {
            showToast(`Drive ${drive.id} is busy and cannot be unmounted`, 'warning');
            return;
        }
        const driveNum = idx !== -1 ? (drives[idx].driveIndex ?? idx) : Number(driveId);
        if (Number.isNaN(driveNum) || unmountingDrive === String(driveId)) return;

        setUnmountingDrive(String(driveId));
        try {
            const res = await api.unloadTape(driveNum);
            if (res.success) {
                setDrives(prev => prev.map((d, i) => (String(d.id) === String(driveId) || i === driveNum) ? { ...d, tape: 'None', activity: 'Idle', status: 'Online' } : d));
                showToast(`Tape unloaded from Drive ${driveNum}`, 'success');
            } else {
                setError(res.error || 'Failed to unmount tape from drive');
            }
        } finally {
            setUnmountingDrive(null);
        }
    };

    const handleForceUnload = async (driveId: string | number) => {
        const idx = drives.findIndex(d => String(d.id) === String(driveId));
        const driveNum = idx !== -1 ? (drives[idx].driveIndex ?? idx) : Number(driveId);
        if (Number.isNaN(driveNum) || unmountingDrive === String(driveId)) return;

        setUnmountingDrive(String(driveId));
        try {
            const res = await api.forceUnloadTape(driveNum);
            if (res.success) {
                showToast(`Force unload started for Drive ${driveNum} (JOB-${res.data?.job_id ?? ''})`, 'success');
            } else {
                showToast(res.error || 'Failed to force unload drive', 'error');
            }
        } catch (err) {
            showToast(err instanceof Error ? err.message : 'Failed to force unload drive', 'error');
        } finally {
            setUnmountingDrive(null);
        }
    };

    const handleClearReleaseBlock = async (driveIdx: number, expectedBarcode?: string | null) => {
        setClearingDrive(driveIdx);
        try {
            const res = await api.clearDriveReleaseBlock(driveIdx, expectedBarcode || undefined);
            if (res.success) {
                setReleaseBlocks(prev => {
                    const next = { ...prev };
                    delete next[String(driveIdx)];
                    return next;
                });
                showToast(`Drive ${driveIdx} reconciled and release block cleared`, 'success');
            } else {
                showToast(res.error || `Drive ${driveIdx} reconciliation blocked`, 'error');
            }
        } finally {
            setClearingDrive(null);
        }
    };

    const handleInspectHealth = async (barcode: string) => {
        if (!barcode || barcode === 'None') return;
        const res = await api.getTapeDetails(barcode);
        if (res.success && res.data) {
            setSelectedTape(res.data.tape);
            setPanelOpen(true);
        } else {
            showToast(res.error || 'Failed to load tape details', 'error');
        }
    };

    const handleOpenFullReconcile = async () => {
        setReconcilingAll(true);
        try {
            const res = await api.getLibraryReconciliation();
            if (res.success && res.data?.reconciliation) {
                const rec = res.data.reconciliation;
                setReconcileSummary({
                    db_only: rec.db_only || [],
                    library_only: rec.library_only || [],
                    slot_mismatch: rec.slot_mismatch || [],
                });
            } else {
                showToast(res.error || 'Failed to inspect library reconciliation state', 'error');
            }
        } finally {
            setReconcilingAll(false);
        }
    };

    const handleApplyFullReconcile = async () => {
        if (!reconcileSummary || !isAdmin) return;
        const actions: Array<Record<string, unknown>> = [
            ...reconcileSummary.library_only.map((t) => ({ type: 'add_to_db', barcode: t.barcode, slot: t.library_slot ?? null })),
            ...reconcileSummary.slot_mismatch.map((t) => ({ type: 'update_slot', barcode: t.barcode, new_slot: t.library_slot ?? null })),
            ...reconcileSummary.db_only.map((t) => ({ type: 'remove_from_db', barcode: t.barcode })),
        ];
        if (actions.length === 0) {
            showToast('Inventory is already synchronized', 'success');
            setReconcileSummary(null);
            return;
        }
        setReconcilingAll(true);
        try {
            const res = await api.applyLibraryReconciliation(actions);
            if (res.success) {
                showToast(`Library reconciliation applied (${actions.length} actions)`, 'success');
                setReconcileSummary(null);
            } else {
                showToast(res.error || 'Library reconciliation failed', 'error');
            }
        } finally {
            setReconcilingAll(false);
        }
    };

    const handleLibraryRecovery = async () => {
        if (!isAdmin || recoverConfirmText.trim() !== 'RECOVER') return;
        setRecovering(true);
        try {
            const res = await api.recoverLibrary(0);
            if (res.success) {
                showToast('Library recovery completed', 'success');
                setRecoverModalOpen(false);
                setRecoverConfirmText('');
            } else {
                showToast(res.error || 'Library recovery failed', 'error');
            }
        } finally {
            setRecovering(false);
        }
    };
    return (
        <div className="flex flex-col gap-8">
            <header className="flex items-center justify-between">
                <div>
                    <h1 className="text-xl font-bold tracking-tight text-white uppercase antialiased">Equipment Topology</h1>
                    <div className="flex items-center gap-2 mt-1">
                        {scanning ? (
                            <>
                                <div className="size-1 rounded-full bg-primary animate-pulse"></div>
                                <span className="text-[10px] text-primary font-mono uppercase tracking-widest">Scanning Hardware...</span>
                            </>
                        ) : (
                            <>
                                <div className="size-1 rounded-full bg-green-500"></div>
                                <span className="text-[10px] text-[#a1a1aa] font-mono uppercase tracking-widest">Topology Synchronized</span>
                            </>
                        )}
                    </div>
                </div>
                <div className="flex items-center gap-6">
                    <LibrarySelector />
                    <div className="flex gap-3">
                        <button
                            type="button"
                            onClick={handleRescan}
                            disabled={scanning || anyDriveBusy}
                            title={anyDriveBusy ? 'Rescan disabled while drives are busy or blocked' : 'Scan SCSI bus and library inventory'}
                            className="flex items-center gap-2 bg-primary hover:bg-green-400 text-black px-4 py-2 rounded text-[10px] font-bold transition-all shadow-[0_4px_12px_rgba(25,230,100,0.2)] uppercase tracking-widest disabled:opacity-50 disabled:cursor-not-allowed"
                        >
                            <AppIcon name="refresh" className={cn("text-[18px]", scanning && "animate-spin")} />
                            {scanning ? 'Scanning...' : 'Re-Scan Bus'}
                        </button>
                        <button
                            type="button"
                            onClick={() => setCalibrationOpen(true)}
                            className="flex items-center gap-2 bg-[#18181b] border border-[#27272a] hover:border-primary/50 text-[#a1a1aa] hover:text-white px-4 py-2 rounded text-[10px] font-bold transition-all uppercase tracking-widest"
                        >
                            <AppIcon name="settings_suggest" className="text-[18px]" />
                            Calibrate Drive Map
                        </button>
                        {isAdmin && (
                            <>
                                <button
                                    type="button"
                                    disabled={reconcilingAll}
                                    onClick={() => void handleOpenFullReconcile()}
                                    className="flex items-center gap-2 bg-[#18181b] border border-[#27272a] hover:border-primary/50 text-[#a1a1aa] hover:text-white px-4 py-2 rounded text-[10px] font-bold transition-all uppercase tracking-widest disabled:opacity-50"
                                >
                                    <AppIcon name="sync" className="text-[18px]" />
                                    {reconcilingAll ? 'Checking...' : 'Reconcile'}
                                </button>
                                <button
                                    type="button"
                                    onClick={() => {
                                        setRecoverConfirmText('');
                                        setRecoverModalOpen(true);
                                    }}
                                    className="flex items-center gap-2 bg-red-500/10 border border-red-500/40 hover:bg-red-500/20 text-red-200 px-4 py-2 rounded text-[10px] font-bold transition-all uppercase tracking-widest"
                                >
                                    <AppIcon name="healing" className="text-[18px]" />
                                    Library Recovery
                                </button>
                            </>
                        )}
                    </div>
                </div>
            </header>

            {maintenanceActive && (
                <div role="status" data-testid="maintenance-active-banner" className="flex items-center gap-3 px-4 py-3 rounded bg-amber-500/10 border border-amber-500/40 text-amber-200 text-xs">
                    <AppIcon name="construction" className="text-amber-300 text-base" />
                    <span className="font-semibold uppercase tracking-wider">Maintenance Window Active</span>
                    <span className="text-amber-200/80">Scheduled operations may be paused during this window.</span>
                </div>
            )}

            {Object.keys(releaseBlocks).length > 0 && (
                <div className="bg-red-950/30 border border-red-500/40 rounded p-4 space-y-3" data-testid="drive-release-blocks-banner">
                    <div className="flex items-center justify-between gap-4">
                        <div className="text-xs font-bold text-red-200 uppercase tracking-wider">
                            Unresolved Drive Release Block — Manual Reconciliation Required
                        </div>
                    </div>
                    {Object.entries(releaseBlocks).map(([driveKey, block]) => {
                        const driveNum = Number(block.drive ?? driveKey);
                        return (
                            <div key={driveKey} className="flex flex-wrap items-center justify-between gap-4 bg-[#121214] border border-red-500/20 rounded px-3 py-2.5 text-xs">
                                <div className="space-y-1">
                                    <div className="font-mono text-white">
                                        Drive {driveKey}{block.barcode ? ` · Cartridge ${block.barcode}` : ''} · Last step: {block.last_confirmed_step || 'unknown'}
                                    </div>
                                    <div className="text-red-300/90">{block.error}</div>
                                    {block.next_action && <div className="text-[#a1a1aa]">{block.next_action}</div>}
                                </div>
                                <button
                                    type="button"
                                    disabled={clearingDrive === driveNum}
                                    onClick={() => handleClearReleaseBlock(driveNum, block.barcode)}
                                    className="px-3 py-1.5 rounded bg-red-500/20 border border-red-400/50 text-red-100 hover:bg-red-500/30 text-[10px] font-bold uppercase tracking-wider disabled:opacity-50"
                                >
                                    {clearingDrive === driveNum ? 'Reconciling...' : 'Reconcile & Clear Release Block'}
                                </button>
                            </div>
                        );
                    })}
                </div>
            )}

            {error ? (
                <ErrorState
                    title="Hardware Query Failed"
                    message={error}
                    retry={() => window.location.reload()}
                    retryLabel="Retry Inspection"
                />
            ) : (
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
                    {/* Drives Section */}
                    <div className="space-y-6">
                        <div className="flex items-center justify-between px-2">
                            <h2 className="text-[10px] font-bold text-white uppercase tracking-[0.3em]">Physical_Drives</h2>
                            <span className="text-[10px] font-mono text-[#a1a1aa]">{drives.length} Detected</span>
                        </div>
                        <div className="space-y-4">
                            {loading ? (
                                <div className="animate-pulse space-y-4">
                                    <div className="h-40 bg-[#18181b] rounded border border-[#27272a]"></div>
                                    <div className="h-40 bg-[#18181b] rounded border border-[#27272a]"></div>
                                </div>
                            ) : drives.length === 0 ? (
                                <EmptyState
                                    title="No Tape Drives Detected"
                                    className="py-12"
                                />
                            ) : drives.map((drive) => (
                                <div key={drive.id} className="bg-[#121214] border border-[#27272a] rounded p-6 group hover:border-primary/30 transition-all relative overflow-hidden">
                                    <div className="absolute top-0 right-0 w-24 h-24 bg-gradient-to-br from-transparent to-white/[0.02] pointer-events-none"></div>
                                    <div className="flex items-start justify-between relative z-10">
                                        <div className="flex gap-4">
                                            <div className={cn(
                                                "size-12 rounded flex items-center justify-center border",
                                                drive.status === 'Online' ? "bg-primary/10 border-primary/20 text-primary" : "bg-[#18181b] border-[#27272a] text-[#a1a1aa]"
                                            )}>
                                                <HardDrive className="size-7" />
                                            </div>
                                            <div>
                                                <div className="flex items-center gap-2">
                                                    <h3 className="text-sm font-bold text-white uppercase tracking-tight font-mono">{drive.id}</h3>
                                                    <span className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest bg-black/40 px-1.5 py-0.5 rounded border border-[#27272a]">{drive.type}</span>
                                                </div>
                                                <div className="flex items-center gap-3 mt-2 flex-wrap">
                                                    <span className={cn(
                                                        "text-[10px] font-bold uppercase tracking-widest flex items-center gap-1.5",
                                                        drive.status === 'Online' ? "text-primary" : "text-[#a1a1aa]"
                                                    )}>
                                                        <div className={cn("size-1.5 rounded-full", drive.status === 'Online' ? "bg-primary animate-pulse" : "bg-destructive")}></div>
                                                        {drive.status} ({drive.readiness || 'ready'})
                                                    </span>
                                                    <div className="size-1 rounded-full bg-[#27272a]"></div>
                                                    {drive.tape !== 'None' ? (
                                                        <button
                                                            type="button"
                                                            onClick={() => handleInspectHealth(drive.tape)}
                                                            className="text-[10px] font-bold uppercase tracking-widest hover:underline text-primary cursor-pointer"
                                                        >
                                                            {drive.health !== null
                                                                ? `30d Health: ${drive.health}% ${drive.predStatus || ''}${drive.alertTotal ? ` · ${drive.alertCritical || 0} crit / ${drive.alertWarning || 0} warn` : ' · 0 alerts'}`
                                                                : 'Inspect Mounted Tape'}
                                                        </button>
                                                    ) : (
                                                        <span className={cn(
                                                            "text-[10px] font-bold uppercase tracking-widest",
                                                            drive.health === null ? "text-[#a1a1aa]" :
                                                                drive.predStatus === 'healthy' ? "text-primary" :
                                                                    drive.predStatus === 'degraded' ? "text-amber-300" : "text-destructive-text"
                                                        )}>
                                                            {drive.health !== null
                                                                ? `30d Health: ${drive.health}% ${drive.predStatus || ''}${drive.alertTotal ? ` · ${drive.alertCritical || 0} crit / ${drive.alertWarning || 0} warn` : ' · 0 alerts'}`
                                                                : 'No Telemetry'}
                                                        </span>
                                                    )}
                                                    {drive.cleaningNeeded && (
                                                        <span className="px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-amber-300 text-[9px] font-mono uppercase">
                                                            Cleaning Req
                                                        </span>
                                                    )}
                                                </div>
                                            </div>
                                        </div>
                                        <div className="text-right">
                                            <div className="text-xs font-mono text-white/50 uppercase tracking-tighter">{drive.activity}</div>
                                            <div className="text-lg font-bold font-mono text-white mt-1">{drive.speed}</div>
                                        </div>
                                    </div>

                                    {drive.tape !== 'None' && (
                                        <div className="mt-6 pt-6 border-t border-[#27272a] flex items-center justify-between gap-2 flex-wrap">
                                            <div className="flex items-center gap-3">
                                                <span className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest">Mounted_Media:</span>
                                                <span className="text-[10px] font-mono font-bold text-primary flex items-center gap-2 bg-primary/5 px-2 py-1 rounded border border-primary/10">
                                                    <CassetteTape className="size-3.5" />
                                                    {drive.tape}
                                                </span>
                                            </div>
                                            <div className="flex items-center gap-2">
                                                <button
                                                    type="button"
                                                    disabled={isDriveBusy(drive) || unmountingDrive === drive.id}
                                                    onClick={() => setConfirmModal({ isOpen: true, driveId: drive.id, tape: drive.tape, type: 'unmount' })}
                                                    className="group/unmount flex items-center gap-2 px-3 py-1.5 rounded bg-warning/10 border border-warning/30 text-warning hover:bg-warning/20 hover:border-warning/60 transition-all text-[9px] font-bold uppercase tracking-widest cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                                                >
                                                    <AppIcon name="eject" className="text-[16px] group-hover/unmount:animate-bounce" />
                                                    {unmountingDrive === drive.id ? 'Unmounting...' : 'Unmount'}
                                                </button>
                                                {isAdmin && (
                                                    <button
                                                        type="button"
                                                        disabled={unmountingDrive === drive.id}
                                                        onClick={() => setConfirmModal({ isOpen: true, driveId: drive.id, tape: drive.tape, type: 'force_unload' })}
                                                        className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-destructive/15 border border-destructive/30 text-destructive-text hover:bg-destructive hover:text-white transition-all text-[9px] font-bold uppercase tracking-widest cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                                                        title="Admin Force-Unload Drive to Slot"
                                                    >
                                                        <AppIcon name="warning" className="text-[14px]" />
                                                        Force Unload
                                                    </button>
                                                )}
                                            </div>
                                        </div>
                                    )}
                                </div>
                            ))}
                        </div>
                    </div>

                    {/* Libraries Section */}
                    <div className="space-y-6">
                        <div className="flex items-center justify-between px-2">
                            <h2 className="text-[10px] font-bold text-white uppercase tracking-[0.3em]">Media_Changers</h2>
                            <span className="text-[10px] font-mono text-[#a1a1aa]">{libraries.length} Active</span>
                        </div>
                        <div className="space-y-4">
                            {loading ? (
                                <div className="animate-pulse space-y-4">
                                    <div className="h-40 bg-[#18181b] rounded border border-[#27272a]"></div>
                                </div>
                            ) : libraries.length === 0 ? (
                                <EmptyState
                                    title="No Libraries Detected"
                                    className="py-12"
                                />
                            ) : libraries.map((lib) => (
                                <div key={lib.id} className="bg-[#121214] border border-[#27272a] rounded p-8 group hover:border-primary/30 transition-all">
                                    <div className="flex items-start justify-between mb-8">
                                        <div className="flex gap-5">
                                            <div className="size-14 rounded bg-primary/10 border border-primary/20 text-primary flex items-center justify-center shadow-[0_0_15px_rgba(25,230,100,0.1)]">
                                                <Server className="size-8" />
                                            </div>
                                            <div>
                                                <h3 className="text-lg font-bold text-white uppercase tracking-tight">{lib.name}</h3>
                                                <div className="flex items-center gap-3 mt-1.5">
                                                    <span className="text-[10px] font-bold text-primary uppercase tracking-widest">{lib.status}</span>
                                                    <div className="size-1 rounded-full bg-[#27272a]"></div>
                                                    <span className="text-[10px] font-mono text-[#a1a1aa]">{lib.id}</span>
                                                </div>
                                            </div>
                                        </div>
                                        <div className="text-right">
                                            <div className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] mb-1">Status</div>
                                            <div className="text-xs font-mono text-primary flex items-center justify-end gap-1.5">
                                                <div className="size-1 rounded-full bg-primary ring-4 ring-primary/10"></div>
                                                ONLINE
                                            </div>
                                        </div>
                                    </div>

                                    <div className="grid grid-cols-2 gap-6 bg-black/30 rounded p-6 border border-[#27272a]">
                                        <div>
                                            <div className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] mb-2">Slot_Capacity</div>
                                            <div className="flex items-end gap-2">
                                                <span className="text-2xl font-bold font-mono text-white leading-none">{lib.slots.split(' / ')[0]}</span>
                                                <span className="text-xs text-[#a1a1aa] font-mono pb-0.5">/ {lib.slots.split(' / ')[1]}</span>
                                            </div>
                                            <div className="w-full h-1 bg-[#27272a] rounded-full mt-3 overflow-hidden">
                                                {(() => {
                                                    const [usedStr, totalStr] = lib.slots.split(' / ');
                                                    const used = Number(usedStr) || 0;
                                                    const total = Number(totalStr) || 0;
                                                    const pct = total > 0 ? Math.min(100, Math.round((used / total) * 100)) : 0;
                                                    return <div className="h-full bg-primary rounded-full shadow-[0_0_8px_rgba(25,230,100,0.5)]" style={{ width: `${pct}%` }}></div>;
                                                })()}
                                            </div>
                                        </div>
                                        <div>
                                            <div className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] mb-2">Assigned_Drives</div>
                                            <div className="text-2xl font-bold font-mono text-white leading-none">{lib.drives}</div>
                                            <div className="flex gap-1 mt-3">
                                                {[1, 2, 3, 4].map(i => (
                                                    <div key={i} className={cn("h-1 flex-1 rounded-full", i <= lib.drives ? "bg-primary" : "bg-[#27272a]")}></div>
                                                ))}
                                            </div>
                                        </div>
                                    </div>

                                    <div className="mt-8 flex gap-3">
                                        <button type="button" onClick={() => navigate('/tapes')} className="flex-1 py-3 rounded bg-[#18181b] border border-[#27272a] text-[10px] font-bold text-[#a1a1aa] hover:text-white uppercase tracking-widest transition-all">Inventory Browse</button>
                                        <button type="button" onClick={() => navigate('/?focus=library')} className="flex-1 py-3 rounded bg-[#18181b] border border-[#27272a] text-[10px] font-bold text-[#a1a1aa] hover:text-white uppercase tracking-widest transition-all">Move Command</button>
                                    </div>
                                </div>
                            ))}
                        </div>
                    </div>
                </div>
            )}

            <ConfirmationModal
                isOpen={confirmModal.isOpen}
                onClose={() => setConfirmModal({ isOpen: false, driveId: null, tape: null, type: 'unmount' })}
                onConfirm={() => {
                    if (confirmModal.type === 'unmount' && confirmModal.driveId) {
                        void handleUnmount(confirmModal.driveId);
                    } else if (confirmModal.type === 'force_unload' && confirmModal.driveId) {
                        void handleForceUnload(confirmModal.driveId);
                    } else if (confirmModal.type === 'lock' && confirmModal.tape) {
                        void handleLockTape(confirmModal.tape);
                    }
                }}
                title={
                    confirmModal.type === 'unmount'
                        ? "Unmount Media"
                        : confirmModal.type === 'force_unload'
                            ? "Admin Force Unload"
                            : "Apply Permanent WORM Lock"
                }
                message={
                    confirmModal.type === 'unmount'
                        ? `Are you sure you want to unmount tape ${confirmModal.tape} from ${confirmModal.driveId}? The media will be returned to its storage slot.`
                        : confirmModal.type === 'force_unload'
                            ? `Force-unload tape ${confirmModal.tape} from ${confirmModal.driveId} directly back to a storage slot? Use only when normal unmount fails and no active I/O is running.`
                            : `CRITICAL: You are about to apply a Permanent WORM Lock to tape ${confirmModal.tape}. Once locked, this media CANNOT be formatted, wiped, or overwritten for the duration of its retention period. This action is irreversible.`
                }
                variant={confirmModal.type === 'unmount' ? "info" : "danger"}
                confirmText={
                    confirmModal.type === 'unmount'
                        ? "Unmount"
                        : confirmModal.type === 'force_unload'
                            ? "Force Unload"
                            : "Lock Media Permanently"
                }
            />

            <ContextPanel
                tape={selectedTape}
                isOpen={panelOpen}
                onClose={() => setPanelOpen(false)}
                onUnload={() => {
                    if (selectedTape?.drive_id !== undefined) {
                        void handleUnmount(String(selectedTape.drive_id));
                    }
                }}
                onLock={(barcode) => setConfirmModal({ isOpen: true, driveId: null, tape: barcode, type: 'lock' })}
            />

            <CalibrationWizard
                isOpen={calibrationOpen}
                onClose={() => setCalibrationOpen(false)}
            />

            <ExternalMediaPanel />

            <Modal
                isOpen={recoverModalOpen}
                onClose={() => setRecoverModalOpen(false)}
                titleId="library-recovery-title"
                panelClassName="w-full max-w-md bg-[#121214] border border-red-500/40 rounded-lg shadow-2xl overflow-hidden"
            >
                <div className="p-6 space-y-4">
                    <h3 id="library-recovery-title" className="text-sm font-bold text-red-200 uppercase tracking-wider">
                        Library Recovery
                    </h3>
                    <p className="text-xs text-[#a1a1aa] leading-relaxed">
                        This runs the admin hardware recovery routine to clear stuck robotics or inconsistent drive states.
                        Ensure no active backup or restore job is writing to tape. Type <span className="font-mono text-white">RECOVER</span> to proceed.
                    </p>
                    <input
                        type="text"
                        aria-label="Type RECOVER to confirm"
                        value={recoverConfirmText}
                        onChange={(e) => setRecoverConfirmText(e.target.value)}
                        placeholder="RECOVER"
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm font-mono text-white focus:border-red-500/60 outline-none"
                    />
                    <div className="flex justify-end gap-3 pt-2">
                        <button
                            type="button"
                            onClick={() => setRecoverModalOpen(false)}
                            className="px-4 py-2 text-[#a1a1aa] hover:text-white text-[10px] font-bold uppercase tracking-widest"
                        >
                            Cancel
                        </button>
                        <button
                            type="button"
                            disabled={recoverConfirmText.trim() !== 'RECOVER' || recovering}
                            onClick={() => void handleLibraryRecovery()}
                            className="px-4 py-2 rounded bg-destructive hover:bg-red-500 text-white text-[10px] font-bold uppercase tracking-widest disabled:opacity-50"
                        >
                            {recovering ? 'Recovering...' : 'Run Recovery'}
                        </button>
                    </div>
                </div>
            </Modal>

            <ConfirmationModal
                isOpen={reconcileSummary !== null}
                onClose={() => setReconcileSummary(null)}
                onConfirm={() => void handleApplyFullReconcile()}
                title="Apply Library Reconciliation"
                message={reconcileSummary
                    ? `Found ${reconcileSummary.library_only.length} tape(s) only in library, ${reconcileSummary.slot_mismatch.length} slot mismatch(es), and ${reconcileSummary.db_only.length} tape(s) only in database. Apply reconciliation updates to match physical library inventory?`
                    : ''}
                variant="warning"
                confirmText="Apply Reconciliation"
            />
        </div>
    )
}

