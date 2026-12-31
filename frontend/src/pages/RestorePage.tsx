import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { api, Tape } from '../lib/api';
import { useDemoMode } from '../lib/demoModeData';
import { useSocket } from '../contexts/socketStore';
import { Checkbox } from '../components/ui/Checkbox';
import { cn } from '../lib/utils';
import { formatStorageBytes, formatLocalTimestamp } from '../lib/format';
import { isCleaningTape, isPlaceholderTape } from '../lib/media';
import { AppIcon } from '../components/ui/AppIcon';
import { Modal } from '../components/ui/Modal';
import { MediaSearchPanel } from '../components/restore/MediaSearchPanel';

const MOCK_FILES = [
    { name: 'database_backup_2023.sql', size: '450.0 GB', date: 'Oct 15, 2023', tapeId: 'LTO-8-0042', icon: 'database', selected: true, isEncrypted: true },
    { name: 'project_alpha_v2.tar.gz', size: '120.0 GB', date: 'Sep 01, 2023', tapeId: 'LTO-8-0039', icon: 'folder_zip', selected: false },
    { name: 'render_final_4k_master.mov', size: '82.4 GB', date: 'Aug 20, 2023', tapeId: 'LTO-8-0042', icon: 'movie', selected: true },
    { name: 'contract_scan_legacy.pdf', size: '1.2 GB', date: 'Jul 11, 2023', tapeId: 'LTO-8-0035', icon: 'description', selected: false },
    { name: 'logs_2022_Q4.zip', size: '45.0 GB', date: 'Jan 02, 2023', tapeId: 'LTO-8-0042', icon: 'folder_zip', selected: true },
];

interface RestoreCatalogRow {
    id: number | string
    name: string
    filePath?: string
    rawBytes?: number
    size: string
    date: string
    archivedAt?: string
    rawTimestamp?: number
    jobId?: number | null
    snapshotId?: number | null
    tapeId: string
    isEncrypted?: boolean
    checksum?: string
    isDuplicate?: boolean
    icon: string
    selected?: boolean
}

interface MountOption {
    id: string
    name: string
    path: string
    type: string
}

interface ApiSearchFileItem {
    id?: number | string
    file_path?: string
    filename?: string
    file_name?: string
    name?: string
    file_size?: number
    size?: number
    created_at?: string
    archived_at?: string
    job_id?: number | null
    backup_job_id?: number | null
    snapshot_id?: number | null
    tape_barcode?: string
    barcode?: string
    is_encrypted?: boolean
    checksum?: string
}

interface VerificationSummary {
    verified?: boolean
    verified_count?: number
    failed_count?: number
    message?: string
    summary_text?: string
    [key: string]: unknown
}

export default function RestorePage() {
    const { isDemoMode } = useDemoMode();
    const { socket } = useSocket();

    const [files, setFiles] = useState<RestoreCatalogRow[]>(isDemoMode ? MOCK_FILES.map((f, idx) => ({ ...f, id: idx + 1 })) : []);
    const [loading, setLoading] = useState(!isDemoMode);
    const [searchQuery, setSearchQuery] = useState('');
    const [totalFiles, setTotalFiles] = useState<number>(isDemoMode ? MOCK_FILES.length : 0);
    const [pageOffset, setPageOffset] = useState<number>(0);
    const pageSize = 100;
    const [wizardStep, setWizardStep] = useState<'selection' | 'destination' | 'options' | 'confirm'>('selection');

    // Filters
    const [selectedTape, setSelectedTape] = useState<string>('all');
    const [selectedExtension, setSelectedExtension] = useState<string>('all');
    const [showMediaSearch, setShowMediaSearch] = useState<boolean>(false);
    const [recentWindow, setRecentWindow] = useState<'all' | '30d' | '7d'>('all');
    const [filterReferenceMs, setFilterReferenceMs] = useState<number>(() => Date.now());
    const [restoreFeedback, setRestoreFeedback] = useState<{ type: 'success' | 'error'; message: string } | null>(null);
    const [availableTapes, setAvailableTapes] = useState<string[]>([]);
    const [availableExtensions] = useState<string[]>(['.bin', '.txt', '.sql', '.tar', '.gz']);

    // Restore Options
    const [restoring, setRestoring] = useState(false);
    const [selectedDestination, setSelectedDestination] = useState<MountOption | null>(null);
    const [customDestination, setCustomDestination] = useState('/var/lib/fossilsafe/restore');
    const [mounts, setMounts] = useState<MountOption[]>([]);
    const [decryptionPassword, setDecryptionPassword] = useState('');
    const [simulationMode, setSimulationMode] = useState(false);
    const [overwriteExisting, setOverwriteExisting] = useState(false);

    const [totalSlots, setTotalSlots] = useState<number>(0);
    const [showModal, setShowModal] = useState(false);
    const [tapeLoadRequest, setTapeLoadRequest] = useState<{ barcode: string; drive: string; restoreId?: number } | null>(null);

    const [verificationResult, setVerificationResult] = useState<VerificationSummary | null>(null);
    const searchSeqRef = useRef(0);

    useEffect(() => {
        const fetchData = async () => {
            if (isDemoMode) {
                setTotalSlots(24);
                setAvailableTapes(['LTO-8-0042', 'LTO-8-0039', 'LTO-8-0035']);
                setMounts([
                    { id: 'usb_1', name: 'USB Drive: SAN-2GB', path: '/mnt/usb/SAN2GB', type: 'usb' },
                    { id: 'local_default', name: 'Local Recovery Folder', path: '/var/lib/fossilsafe/restore', type: 'local' }
                ]);
                return;
            }

            // Stats
            api.getSystemStats().then(res => {
                if (res.success && res.data) setTotalSlots(res.data.total_slots ?? 0);
            });

            // Tapes for filter
            api.getTapes().then(res => {
                if (res.success && res.data) {
                    setAvailableTapes(
                        res.data.tapes
                            .filter((t: Tape) => !isPlaceholderTape(t) && !isCleaningTape(t))
                            .map((t: Tape) => t.barcode)
                    );
                }
            });

            // Mounts for wizard
            api.getSystemMounts().then(res => {
                if (res.success && res.data) {
                    setMounts(res.data.mounts);
                    // Default to local if available
                    const local = res.data.mounts.find((m: MountOption) => m.type === 'local');
                    if (local) setSelectedDestination(local);
                }
            });
        };
        fetchData();
    }, [isDemoMode]);

    useEffect(() => {
        if (!socket) return;
        socket.on('restore_tape_needed', (data: { barcode?: string; tape_barcode?: string; drive_id?: string; job_id?: number }) => {
            const targetBarcode = data.tape_barcode || data.barcode || '';
            if (totalSlots <= 1 && targetBarcode) {
                setTapeLoadRequest({
                    barcode: targetBarcode,
                    drive: data.drive_id || 'DRIVE_A',
                    restoreId: data.job_id,
                });
                setShowModal(true);
            }
        });
        return () => { socket.off('restore_tape_needed'); };
    }, [socket, totalSlots]);

    const [selectedFiles, setSelectedFiles] = useState<RestoreCatalogRow[]>([]);

    const fetchFiles = useCallback(async (query: string, tape: string, ext: string, offset: number) => {
        const seq = ++searchSeqRef.current;
        setFilterReferenceMs(Date.now());
        if (isDemoMode) {
            let filtered = MOCK_FILES.filter(f => f.name.toLowerCase().includes(query.toLowerCase()));
            if (tape !== 'all') filtered = filtered.filter(f => f.tapeId === tape);
            
            setTotalFiles(filtered.length);
            setFiles(filtered.map((f, idx) => ({
                ...f,
                id: idx + 1,
                isDuplicate: filtered.filter(f2 => f2.name === f.name).length > 1,
            })));
            setLoading(false);
            return;
        }

        setLoading(true);
        const searchParams: { query: string; limit: number; offset: number; tape_barcode?: string; extension?: string } = { query, limit: pageSize, offset };
        if (tape !== 'all') searchParams.tape_barcode = tape;
        if (ext !== 'all') searchParams.extension = ext;

        try {
            const res = await api.searchFiles(searchParams);
            if (seq !== searchSeqRef.current) return;
            if (res.success && res.data) {
                const fetchedFiles = res.data.files as ApiSearchFileItem[];
                setTotalFiles(res.data.total ?? res.data.count ?? fetchedFiles.length);
                
                // Track seen file paths/checksums to label multiple versions clearly
                const pathCounts = new Map<string, number>();
                fetchedFiles.forEach((f) => {
                    const fp = f.file_path || f.filename || f.file_name || '';
                    pathCounts.set(fp, (pathCounts.get(fp) || 0) + 1);
                });

                setFiles(fetchedFiles.map((f, idx) => {
                    const fp = f.file_path || f.filename || f.file_name || f.name || '';
                    const isDuplicate = (pathCounts.get(fp) || 0) > 1;
                    const rawSize = Number(f.file_size ?? f.size ?? 0) || 0;
                    const rawTs = f.created_at || f.archived_at;
                    const archivedDate = rawTs ? new Date(rawTs) : null;
                    return {
                        id: f.id ?? idx + 1,
                        name: f.filename || f.file_name || f.name || f.file_path || 'Unknown',
                        filePath: fp,
                        rawBytes: rawSize,
                        size: formatStorageBytes(rawSize),
                        date: rawTs ? formatLocalTimestamp(rawTs, 'date') : 'Unknown',
                        archivedAt: rawTs ? formatLocalTimestamp(rawTs, 'datetime') : '—',
                        rawTimestamp: archivedDate ? archivedDate.getTime() : undefined,
                        jobId: f.job_id ?? f.backup_job_id ?? null,
                        snapshotId: f.snapshot_id ?? null,
                        tapeId: f.tape_barcode || f.barcode || 'UNK',
                        isEncrypted: Boolean(f.is_encrypted),
                        checksum: f.checksum,
                        isDuplicate,
                        icon: (f.filename || f.file_name || '')?.endsWith('.sql') ? 'database' : (f.filename || f.file_name || '')?.endsWith('.zip') || (f.filename || f.file_name || '')?.endsWith('.gz') ? 'folder_zip' : 'description',
                    };
                }));
            }
        } catch (err) {
            if (seq !== searchSeqRef.current) return;
            console.error("Search failed:", err);
            setRestoreFeedback({ type: 'error', message: err instanceof Error ? err.message : 'File search failed' });
        }
        if (seq === searchSeqRef.current) setLoading(false);
    }, [isDemoMode, pageSize]);

    useEffect(() => {
        queueMicrotask(() => setPageOffset(0));
    }, [searchQuery, selectedTape, selectedExtension]);

    useEffect(() => {
        const timer = setTimeout(() => {
            fetchFiles(searchQuery, selectedTape, selectedExtension, pageOffset);
        }, 300);
        return () => clearTimeout(timer);
    }, [searchQuery, selectedTape, selectedExtension, pageOffset, fetchFiles]);

    const totalSizeBytes = selectedFiles.reduce((acc, f) => {
        if (typeof f.rawBytes === 'number') return acc + f.rawBytes;
        const val = parseFloat(String(f.size || '0'));
        return acc + (Number.isFinite(val) ? val : 0);
    }, 0);
    const totalSize = formatStorageBytes(totalSizeBytes);

    const toggleFile = (file: RestoreCatalogRow) => {
        if (wizardStep === 'confirm') {
            setWizardStep('selection');
            setRestoreFeedback({ type: 'error', message: 'Selection changed; please review your restore summary again.' });
        }
        setSelectedFiles(prev => {
            const exists = prev.find(f => f.id === file.id);
            if (exists) {
                return prev.filter(f => f.id !== file.id);
            } else {
                return [...prev, file];
            }
        });
    };

    const visibleFiles = useMemo(() => {
        const cutoffMs = recentWindow === 'all'
            ? 0
            : filterReferenceMs - (recentWindow === '7d' ? 7 : 30) * 86400000;
        return cutoffMs > 0
            ? files.filter(f => !f.rawTimestamp || f.rawTimestamp >= cutoffMs)
            : files;
    }, [files, recentWindow, filterReferenceMs]);

    const handleToggleAll = (checked: boolean) => {
        if (wizardStep === 'confirm') {
            setWizardStep('selection');
            setRestoreFeedback({ type: 'error', message: 'Selection changed; please review your restore summary again.' });
        }
        if (checked) {
            setSelectedFiles(prev => {
                const existingIds = new Set(prev.map(p => p.id));
                const newItems = visibleFiles.filter(f => !existingIds.has(f.id));
                return [...prev, ...newItems];
            });
        } else {
            const visibleIds = new Set(visibleFiles.map(f => f.id));
            setSelectedFiles(prev => prev.filter(p => !visibleIds.has(p.id)));
        }
    };

    const allSelected = visibleFiles.length > 0 && visibleFiles.every(f => selectedFiles.some(sf => sf.id === f.id));

    return (
        <div className="flex h-full overflow-hidden bg-[#09090b] relative -m-4 md:-m-6">
            <div className="flex flex-col lg:flex-row flex-1 overflow-y-auto lg:overflow-hidden">
                {/* Left Pane: Search & Browse */}
                <div className="flex-1 flex flex-col border-b lg:border-b-0 lg:border-r border-[#27272a] min-w-0">
                    <div className="p-4 border-b border-[#27272a] bg-[#121214]/50 flex flex-col gap-4">
                        <div className="relative group">
                            <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none text-[#a1a1aa] group-focus-within:text-primary transition-colors">
                                <AppIcon name="search" className="text-lg" />
                            </div>
                            <input
                                className="block w-full rounded border-[#27272a] bg-black/40 pl-10 pr-4 py-2.5 text-xs text-white placeholder-[#71717a] focus:border-primary/50 focus:ring-0 transition-all font-mono outline-none"
                                placeholder="Search archive by filename..."
                                type="text"
                                value={searchQuery}
                                onChange={(e) => setSearchQuery(e.target.value)}
                            />
                        </div>
                        <div className="flex flex-wrap gap-2">
                            <button
                                type="button"
                                onClick={() => setShowMediaSearch((v) => !v)}
                                className="rounded border border-sky-500/40 bg-sky-950/30 px-3 py-1.5 text-[11px] font-medium text-sky-300 hover:bg-sky-900/40"
                            >
                                {showMediaSearch ? 'Hide Offline Media Previews' : 'Offline Media Previews'}
                            </button>
                            <select
                                value={selectedTape}
                                onChange={(e) => setSelectedTape(e.target.value)}
                                className="bg-[#18181b] border border-[#27272a] text-[#a1a1aa] text-[9px] font-bold uppercase tracking-wider px-3 py-1.5 rounded outline-none focus:border-primary/40"
                            >
                                <option value="all">All Tapes</option>
                                {availableTapes.map(t => <option key={t} value={t}>{t}</option>)}
                            </select>
                            <select
                                value={selectedExtension}
                                onChange={(e) => setSelectedExtension(e.target.value)}
                                className="bg-[#18181b] border border-[#27272a] text-[#a1a1aa] text-[9px] font-bold uppercase tracking-wider px-3 py-1.5 rounded outline-none focus:border-primary/40"
                            >
                                <option value="all">Any Extension</option>
                                {availableExtensions.map(e => <option key={e} value={e}>{e.toUpperCase()}</option>)}
                            </select>
                            <select
                                value={recentWindow}
                                onChange={(e) => setRecentWindow(e.target.value as 'all' | '30d' | '7d')}
                                className="bg-[#18181b] border border-[#27272a] text-[#a1a1aa] text-[9px] font-bold uppercase tracking-wider px-3 py-1.5 rounded outline-none focus:border-primary/40"
                            >
                                <option value="all">All Time</option>
                                <option value="30d">Recent: 30D</option>
                                <option value="7d">Recent: 7D</option>
                            </select>
                        </div>
                        {showMediaSearch && (
                            <div className="pt-2">
                                <MediaSearchPanel />
                            </div>
                        )}
                    </div>

                    <div className="grid grid-cols-[40px_1fr_100px_140px_120px] gap-2 px-4 py-2 border-b border-[#27272a] bg-[#18181b] text-[9px] font-bold uppercase tracking-widest text-[#a1a1aa] select-none sticky top-0 z-10">
                        <div className="flex items-center justify-center">
                            <Checkbox checked={allSelected} onChange={handleToggleAll} />
                        </div>
                        <div className="flex items-center">File Name</div>
                        <div className="flex items-center justify-end">Size</div>
                        <div className="flex items-center pl-4">Archived</div>
                        <div className="flex items-center pl-2">Tape ID</div>
                    </div>

                    <div className="flex-1 overflow-y-auto bg-[#09090b] custom-scrollbar">
                        {loading ? (
                            <div className="flex flex-col items-center justify-center h-full gap-4 text-[#a1a1aa]">
                                <div className="size-8 rounded-full border-2 border-primary/20 border-t-primary animate-spin"></div>
                                <span className="text-[10px] font-bold uppercase tracking-widest">Searching...</span>
                            </div>
                        ) : visibleFiles.length === 0 ? (
                            <div className="flex flex-col items-center justify-center h-full text-[#a1a1aa]">
                                <AppIcon name="search_off" className="text-4xl mb-2 opacity-20" />
                                <span className="text-[10px] font-bold uppercase tracking-widest">No objects found</span>
                            </div>
                        ) : (
                            <table className="w-full text-left border-collapse">
                                <tbody className="divide-y divide-[#27272a] text-xs">
                                    {visibleFiles.map((file) => {
                                        const isSelected = selectedFiles.some(sf => sf.id === file.id);
                                        return (
                                            <tr 
                                                key={file.id} 
                                                onClick={() => toggleFile(file)} 
                                                className={cn(
                                                    "group cursor-pointer transition-colors border-b border-[#27272a]/50", 
                                                    isSelected ? "bg-primary/[0.04] hover:bg-primary/[0.08]" : "hover:bg-white/[0.02]"
                                                )}
                                            >
                                                <td className="p-3 w-[40px] text-center" onClick={(e) => e.stopPropagation()}>
                                                    <Checkbox checked={isSelected} onChange={() => toggleFile(file)} />
                                                </td>
                                                <td className="p-3 text-[#e4e4e7] font-mono group-hover:text-primary transition-colors flex items-center gap-3">
                                                    <AppIcon name={file.icon} className="text-[#a1a1aa] text-[18px]" />
                                                    <div className="flex flex-col min-w-0">
                                                        <div className="flex items-center gap-2">
                                                            <span className="font-bold tracking-tight truncate max-w-xs" title={file.filePath || file.name}>{file.name}</span>
                                                            {file.isDuplicate && (
                                                                <span className="px-1.5 py-0.5 rounded-[2px] bg-orange-500/10 border border-orange-500/20 text-orange-400 text-[9px] font-bold uppercase tracking-widest whitespace-nowrap">Multi-Version</span>
                                                            )}
                                                        </div>
                                                        <div className="text-[10px] text-[#a1a1aa] font-mono truncate max-w-md">
                                                            {file.filePath || file.name}
                                                            {file.jobId != null ? ` • JOB-${file.jobId}` : ''}
                                                            {` • ID #${file.id}`}
                                                        </div>
                                                        {file.checksum && (
                                                            <span className="text-[9px] text-[#a1a1aa] font-mono truncate">SHA-256: {file.checksum.substring(0, 16)}…</span>
                                                        )}
                                                    </div>
                                                </td>
                                                <td className="p-3 text-right font-mono text-[#a1a1aa] whitespace-nowrap">{file.size}</td>
                                                <td className="p-3 text-[#a1a1aa] whitespace-nowrap pl-6 font-mono text-[10px] uppercase">{file.date}</td>
                                                <td className="p-3">
                                                    <span className={cn(
                                                        "inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-mono border whitespace-nowrap", 
                                                        isSelected ? "bg-primary/10 text-primary border-primary/20" : "bg-[#18181b] border-[#27272a] text-[#a1a1aa]"
                                                    )}>
                                                        {file.tapeId}
                                                    </span>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        )}
                    </div>
                    {!loading && totalFiles > 0 && (
                        <div className="px-4 py-2.5 border-t border-[#27272a] bg-[#121214] flex items-center justify-between text-[10px] font-mono text-[#a1a1aa]">
                            <div>
                                Showing <span className="text-white font-bold">{pageOffset + 1}</span>–<span className="text-white font-bold">{pageOffset + files.length}</span> of <span className="text-white font-bold">{totalFiles.toLocaleString()}</span> files
                                {totalFiles > pageOffset + files.length && (
                                    <span className="ml-2 text-primary/80">• more results available</span>
                                )}
                            </div>
                            <div className="flex items-center gap-2">
                                <button
                                    type="button"
                                    disabled={pageOffset === 0}
                                    onClick={() => setPageOffset(prev => Math.max(0, prev - pageSize))}
                                    className="px-2.5 py-1 rounded border border-[#27272a] bg-[#18181b] text-white disabled:opacity-40 disabled:cursor-not-allowed hover:border-primary/40 transition-colors"
                                >
                                    Previous
                                </button>
                                <button
                                    type="button"
                                    disabled={pageOffset + files.length >= totalFiles}
                                    onClick={() => setPageOffset(prev => prev + pageSize)}
                                    className="px-2.5 py-1 rounded border border-[#27272a] bg-[#18181b] text-white disabled:opacity-40 disabled:cursor-not-allowed hover:border-primary/40 transition-colors"
                                >
                                    Next
                                </button>
                            </div>
                        </div>
                    )}
                </div>

                {/* Right Pane: Restore Wizard */}
                <div className="w-full lg:w-[400px] bg-[#121214] flex flex-col shrink-0 border-t lg:border-t-0 lg:border-l border-[#27272a] shadow-2xl z-10 transition-all">
                    {/* Header with Breadcrumbs */}
                    <div className="p-4 border-b border-[#27272a] bg-[#18181b]/50">
                        <div className="flex gap-1 items-center mb-1">
                            {['Selection', 'Destination', 'Options', 'Confirm'].map((s, i) => (
                                <React.Fragment key={s}>
                                    <span className={cn(
                                        "text-[8px] font-bold uppercase tracking-[0.2em]",
                                        wizardStep === s.toLowerCase() ? "text-primary" : "text-[#a1a1aa]"
                                    )}>{s}</span>
                                    {i < 3 && <AppIcon name="chevron_right" className="text-[10px] text-[#52525b]" />}
                                </React.Fragment>
                            ))}
                        </div>
                        <h2 className="text-[11px] font-bold text-white uppercase tracking-[0.2em]">
                            {wizardStep === 'selection' ? 'Review Cart' : wizardStep === 'destination' ? 'Select Target' : wizardStep === 'options' ? 'Setup Parameters' : 'Final Review'}
                        </h2>
                    </div>

                    {/* Step Content */}
                    <div className="flex-1 overflow-y-auto p-4 flex flex-col gap-4 custom-scrollbar">
                        {wizardStep === 'selection' && (
                            <div className="flex flex-col gap-2">
                                {selectedFiles.length === 0 ? (
                                    <div className="p-8 text-center text-[#a1a1aa] flex flex-col items-center gap-2">
                                        <AppIcon name="shopping_cart" className="text-4xl opacity-30" />
                                        <span className="text-[10px] font-bold uppercase tracking-widest">No files selected</span>
                                    </div>
                                ) : selectedFiles.map((file) => (
                                    <div key={file.id} className="flex gap-3 p-3 rounded bg-black/30 border border-[#27272a] group hover:border-primary/20 transition-all">
                                        <AppIcon name={file.icon} className="text-primary text-[18px]" />
                                        <div className="flex-1 min-w-0">
                                            <p className="text-[10px] font-mono font-bold text-white truncate">{file.name}</p>
                                            <p className="text-[9px] text-[#a1a1aa] font-mono mt-1">{file.size} • {file.tapeId}</p>
                                        </div>
                                        <button
                                            type="button"
                                            aria-label={`Remove ${file.name} from restore selection`}
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                toggleFile(file);
                                            }}
                                            className="text-[#a1a1aa] hover:text-destructive-text transition-colors shrink-0"
                                        >
                                            <AppIcon name="close" className="text-[16px]" />
                                        </button>
                                    </div>
                                ))}
                            </div>
                        )}

                        {wizardStep === 'destination' && (
                            <div className="flex flex-col gap-3">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest mb-1">Predetermined Targets</label>
                                {mounts.map(m => (
                                    <button
                                        key={m.id}
                                        onClick={() => setSelectedDestination(m)}
                                        className={cn(
                                            "flex items-center gap-4 p-4 rounded border transition-all text-left",
                                            selectedDestination?.id === m.id ? "bg-primary/5 border-primary shadow-[0_0_15px_rgba(25,230,100,0.1)]" : "bg-black/40 border-[#27272a] hover:border-[#3f3f46]"
                                        )}
                                    >
                                        <div className={cn("size-10 rounded flex items-center justify-center shrink-0", selectedDestination?.id === m.id ? "bg-primary text-black" : "bg-[#18181b] text-[#a1a1aa]")}>
                                            <AppIcon name={m.type === 'usb' ? 'usb' : 'location_on'} className="text-lg" />
                                        </div>
                                        <div className="flex-1 min-w-0">
                                            <p className={cn("text-[10px] font-bold uppercase tracking-widest", selectedDestination?.id === m.id ? "text-primary" : "text-white")}>{m.name}</p>
                                            <p className="text-[9px] text-[#a1a1aa] font-mono truncate mt-1">{m.path}</p>
                                        </div>
                                        {selectedDestination?.id === m.id && <AppIcon name="check_circle" className="text-primary text-lg" />}
                                    </button>
                                ))}

                                <div className="mt-4 border-t border-[#27272a] pt-4">
                                    <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest mb-2 block">Custom Recovery Path</label>
                                    <div className="flex relative rounded-md overflow-hidden border border-[#27272a] bg-black/40">
                                        <input
                                            className="flex-1 block w-full bg-transparent px-3 py-2.5 text-[10px] text-white font-mono outline-none focus:bg-white/[0.02]"
                                            type="text"
                                            value={customDestination}
                                            onChange={(e) => {
                                                setCustomDestination(e.target.value);
                                                setSelectedDestination(null);
                                            }}
                                        />
                                        <div className="flex items-center px-3 bg-[#18181b] text-[#a1a1aa] border-l border-[#27272a]">
                                            <AppIcon name="edit" className="text-[16px]" />
                                        </div>
                                    </div>
                                </div>
                            </div>
                        )}

                        {wizardStep === 'options' && (
                            <div className="flex flex-col gap-4">
                                {selectedFiles.some((f) => f.isEncrypted) && (
                                    <div className="space-y-3 p-4 bg-orange-500/5 border border-orange-500/20 rounded-lg">
                                        <div className="flex items-center gap-2">
                                            <AppIcon name="vpn_key" className="text-orange-400 text-sm" />
                                            <label className="text-[9px] font-bold text-orange-400 uppercase tracking-widest">Encryption Password</label>
                                        </div>
                                        <input
                                            type="password"
                                            value={decryptionPassword}
                                            onChange={(e) => setDecryptionPassword(e.target.value)}
                                            placeholder="Standard recovery passphrase..."
                                            className="w-full bg-black/60 border border-[#27272a] rounded px-3 py-2.5 text-[10px] font-mono text-white focus:border-orange-500/50 outline-none"
                                        />
                                    </div>
                                )}

                                <div className="flex items-center justify-between p-4 rounded bg-blue-500/5 border border-blue-500/20">
                                    <div className="flex items-center gap-3">
                                        <AppIcon name="verified_user" className="text-blue-400 text-lg" />
                                        <div>
                                            <p className="text-[10px] font-bold text-blue-400 uppercase tracking-widest">Simulation Mode</p>
                                            <p className="text-[10px] text-blue-300/80 font-medium">Verify tape read & checksums without writing to destination</p>
                                        </div>
                                    </div>
                                    <Checkbox checked={simulationMode} onChange={setSimulationMode} />
                                </div>

                                <div className="flex items-center justify-between p-4 rounded bg-[#18181b] border border-[#27272a]">
                                    <div className="flex items-center gap-3">
                                        <AppIcon name="file_copy" className="text-[#a1a1aa] text-lg" />
                                        <div>
                                            <p className="text-[10px] font-bold text-white uppercase tracking-widest">Conflict Policy</p>
                                            <p className="text-[10px] text-[#a1a1aa] font-medium">
                                                {overwriteExisting ? 'Overwrite existing files at destination' : 'Preserve existing files (fail if destination exists)'}
                                            </p>
                                        </div>
                                    </div>
                                    <Checkbox checked={overwriteExisting} onChange={setOverwriteExisting} />
                                </div>
                            </div>
                        )}

                        {wizardStep === 'confirm' && (
                            <div className="flex flex-col gap-5">
                                <div className={cn(
                                    "p-3 rounded border flex items-center justify-between",
                                    simulationMode ? "bg-blue-500/10 border-blue-500/30 text-blue-300" : "bg-amber-500/10 border-amber-500/30 text-amber-300"
                                )}>
                                    <div>
                                        <p className="text-[10px] font-bold uppercase tracking-widest">Execution Mode</p>
                                        <p className="text-xs font-semibold mt-0.5">
                                            {simulationMode ? 'Simulation (Dry-Run — No Disk Writes)' : 'Live Restore (Writes Files to Destination)'}
                                        </p>
                                    </div>
                                </div>
                                <div className="grid grid-cols-2 gap-4">
                                    <div className="p-3 bg-[#18181b] rounded border border-[#27272a]">
                                        <p className="text-[10px] text-[#a1a1aa] uppercase tracking-widest mb-1">Total Files</p>
                                        <p className="text-xl font-bold font-mono text-white tracking-tighter">{selectedFiles.length}</p>
                                    </div>
                                    <div className="p-3 bg-[#18181b] rounded border border-[#27272a]">
                                        <p className="text-[10px] text-[#a1a1aa] uppercase tracking-widest mb-1">Aggregate Size</p>
                                        <p className="text-xl font-bold font-mono text-white tracking-tighter">{totalSize}</p>
                                    </div>
                                </div>
                                <div>
                                    <p className="text-[10px] text-[#a1a1aa] uppercase tracking-widest mb-2">Target Destination (Exact Path)</p>
                                    <div className="p-3 bg-[#18181b] rounded border border-primary/20 flex gap-3 items-center">
                                        <AppIcon name="hard_drive" className="text-primary text-sm" />
                                        <span className="text-xs font-mono text-white break-all font-bold">
                                            {selectedDestination ? selectedDestination.path : customDestination}
                                        </span>
                                    </div>
                                </div>
                                <div className="p-3 bg-[#18181b] rounded border border-[#27272a] space-y-2 text-xs">
                                    <div className="flex justify-between">
                                        <span className="text-[#a1a1aa]">Source Tape(s)</span>
                                        <span className="font-mono text-white">{Array.from(new Set(selectedFiles.map(f => f.tapeId))).join(', ') || '—'}</span>
                                    </div>
                                    <div className="flex justify-between">
                                        <span className="text-[#a1a1aa]">Conflict Policy</span>
                                        <span className="font-mono text-white">{overwriteExisting ? 'Overwrite existing' : 'Preserve existing'}</span>
                                    </div>
                                    <div className="flex justify-between gap-4">
                                        <span className="text-[#a1a1aa] shrink-0">Selected Versions</span>
                                        <span className="font-mono text-white text-right truncate">
                                            {selectedFiles.map(f => `#${f.id}${f.jobId != null ? ` (JOB-${f.jobId})` : ''}`).join(', ')}
                                        </span>
                                    </div>
                                </div>
                                <div className="p-3 bg-primary/5 border border-primary/20 rounded-lg flex gap-3 text-primary">
                                    <AppIcon name="info" className="text-sm mt-0.5" />
                                    <p className="text-[10px] leading-relaxed font-semibold">
                                        System will automatically request tape mounts if required files are currently offline.
                                    </p>
                                </div>
                            </div>
                        )}
                    </div>

                    {/* Footer Actions */}
                    <div className="p-6 border-t border-[#27272a] bg-black/20 flex flex-col gap-3">
                        {restoreFeedback && (
                            <div className={cn(
                                "p-2.5 rounded border text-[10px] font-mono",
                                restoreFeedback.type === 'success'
                                    ? "bg-primary/10 border-primary/30 text-primary"
                                    : "bg-destructive/10 border-destructive/30 text-destructive"
                            )}>
                                {restoreFeedback.message}
                            </div>
                        )}
                        <div className="flex gap-2">
                            {wizardStep !== 'selection' && (
                                <button
                                    onClick={() => setWizardStep(prev => prev === 'confirm' ? 'options' : prev === 'options' ? 'destination' : 'selection')}
                                    className="flex-1 py-3 rounded bg-[#18181b] border border-[#27272a] text-[#a1a1aa] hover:text-white text-[10px] font-bold uppercase tracking-[0.2em] transition-all"
                                >
                                    Back
                                </button>
                            )}
                            {wizardStep !== 'confirm' ? (
                                <button
                                    onClick={() => setWizardStep(prev => prev === 'selection' ? 'destination' : prev === 'destination' ? 'options' : 'confirm')}
                                    disabled={selectedFiles.length === 0 || (wizardStep === 'destination' && !selectedDestination && !customDestination)}
                                    className="flex-[2] py-3 rounded bg-[#27272a] border border-[#3f3f46] text-white hover:border-primary/50 transition-all text-[10px] font-bold uppercase tracking-[0.2em] disabled:opacity-30"
                                >
                                    Continue
                                </button>
                            ) : (
                                <button
                                    type="button"
                                    onClick={async () => {
                                        if (selectedFiles.length === 0) return;
                                        setRestoring(true);
                                        setRestoreFeedback(null);
                                        const res = await api.initiateRestore({
                                            files: selectedFiles.map(f => ({ id: Number(f.id), file_path: f.filePath || f.name })),
                                            destination: selectedDestination ? selectedDestination.path : customDestination,
                                            encryption_password: decryptionPassword,
                                            simulation_mode: simulationMode,
                                            overwrite: overwriteExisting,
                                            confirm: true
                                        });
                                        if (res.success) {
                                            setRestoreFeedback({
                                                type: 'success',
                                                message: simulationMode
                                                    ? `Simulation job #${res.data?.restore_id ?? ''} initiated successfully (no disk writes)`
                                                    : `Restore job #${res.data?.restore_id ?? ''} initiated successfully`
                                            });
                                            if (totalSlots <= 1) {
                                                const req = res.data?.required_tapes || [];
                                                if (req.length > 0) {
                                                    setTapeLoadRequest({
                                                        barcode: req[0],
                                                        drive: 'DRIVE_A',
                                                        restoreId: res.data?.restore_id,
                                                    });
                                                    setShowModal(true);
                                                }
                                            }
                                        } else {
                                            setRestoreFeedback({
                                                type: 'error',
                                                message: res.error || 'Failed to initiate restore'
                                            });
                                        }
                                        setRestoring(false);
                                    }}
                                    disabled={restoring || selectedFiles.length === 0}
                                    className="flex-[2] py-3 rounded bg-primary text-black hover:bg-green-400 disabled:opacity-40 disabled:cursor-not-allowed transition-all text-[10px] font-bold uppercase tracking-[0.2em] shadow-[0_4px_12px_rgba(25,230,100,0.25)] flex items-center justify-center gap-2"
                                >
                                    <AppIcon name={restoring ? 'sync' : 'play_arrow'} className={cn("text-lg", restoring && "animate-spin")} />
                                    {restoring ? 'Starting...' : simulationMode ? 'Run Simulation' : 'Initiate Restore'}
                                </button>
                            )}
                        </div>
                    </div>
                </div>
            </div>

            {/* Verification & Modal Overlays */}
            <Modal
                isOpen={!!verificationResult}
                onClose={() => setVerificationResult(null)}
                ariaLabel="DR Verification Report"
                className="z-[110] bg-black/90"
                panelClassName="w-full max-w-2xl bg-[#121214] rounded overflow-hidden shadow-2xl border border-[#27272a]"
            >
                        <div className="p-6 border-b border-[#27272a] flex justify-between items-center">
                            <h3 className="text-[11px] font-bold text-white uppercase tracking-widest">DR Verification Report</h3>
                            <button type="button" aria-label="Close verification report" onClick={() => setVerificationResult(null)} className="text-[#a1a1aa] hover:text-white">
                                <AppIcon name="close" className="text-lg" />
                            </button>
                        </div>
                        <div className="p-6">
                            <pre className="bg-black/60 p-4 rounded border border-[#27272a] text-[10px] text-blue-400 font-mono leading-relaxed whitespace-pre-wrap max-h-[400px] overflow-y-auto custom-scrollbar">
                                {verificationResult?.summary_text}
                            </pre>
                            <div className="mt-6 flex justify-end gap-3">
                                <button type="button" onClick={() => setVerificationResult(null)} className="px-6 py-2 rounded bg-[#27272a] text-white text-[10px] font-bold uppercase tracking-widest">Dismiss</button>
                                <button type="button" onClick={() => window.print()} className="px-6 py-2 rounded bg-primary text-black text-[10px] font-bold uppercase tracking-widest">Print Certificate</button>
                            </div>
                        </div>
            </Modal>

            <Modal
                isOpen={showModal}
                onClose={() => setShowModal(false)}
                ariaLabel="Media Insertion Required"
                className="z-[100] bg-black/90"
                panelClassName="w-full max-w-md bg-[#121214] rounded border border-[#27272a] animate-in zoom-in-95"
            >
                        <div className="p-8 flex flex-col items-center text-center gap-6">
                            <div className="relative size-20">
                                <div className="absolute inset-0 rounded-full bg-primary/20 animate-ping"></div>
                                <div className="relative rounded-full bg-[#18181b] border-2 border-primary w-full h-full flex items-center justify-center text-primary">
                                    <AppIcon name="settings_input_component" className="text-[40px]" />
                                </div>
                            </div>
                            <div className="space-y-2">
                                <h3 className="text-sm font-bold text-white uppercase tracking-widest">Media Insertion Required</h3>
                                <p className="text-[9px] text-[#a1a1aa] font-bold uppercase tracking-[0.15em] leading-relaxed">System is awaiting volume mount</p>
                            </div>
                            <div className="w-full bg-black/60 border border-[#27272a] rounded p-5 flex flex-col items-center gap-3">
                                <span className="text-[8px] text-[#a1a1aa] uppercase tracking-[0.3em] font-bold">{tapeLoadRequest?.drive || 'DRIVE_A'}</span>
                                <div className="font-mono text-3xl font-bold text-primary tracking-[0.25em]">{tapeLoadRequest?.barcode || 'LTO-TAPE'}</div>
                            </div>
                            <button
                                type="button"
                                onClick={async () => {
                                    if (tapeLoadRequest?.restoreId && tapeLoadRequest.barcode) {
                                        const res = await api.confirmTape(tapeLoadRequest.restoreId, tapeLoadRequest.barcode);
                                        if (!res.success) {
                                            setRestoreFeedback({ type: 'error', message: res.error || 'Failed to confirm tape loaded' });
                                            return;
                                        }
                                        setRestoreFeedback({ type: 'success', message: `Confirmed ${tapeLoadRequest.barcode} ready for restore` });
                                    }
                                    setShowModal(false);
                                }}
                                className="w-full py-3 rounded bg-primary text-black text-[10px] font-bold uppercase tracking-[0.2em]"
                            >Confirm Tape Loaded</button>
                        </div>
            </Modal>
        </div>
    );
}

