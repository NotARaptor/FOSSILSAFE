import React, { useState, useEffect, useRef, useCallback } from "react"
import { useSearchParams } from "react-router-dom"
import { cn } from "@/lib/utils"
import { useDemoMode } from "@/lib/demoModeData"
import { api, Job, Tape } from "@/lib/api"
import {
    formatJobTypeLabel,
    formatLocalTimestamp,
    getDisplayTimeZone,
    isActiveJobStatus,
    isHistoryJobStatus,
} from "@/lib/format"
import { isPlaceholderTape } from "@/lib/media"
import { useToast } from "@/contexts/toastStore"
import CreateJobWizard from "@/components/CreateJobWizard"
import { ContextPanel } from "@/components/ContextPanel"
import ConfirmationModal from "@/components/ui/ConfirmationModal"
import { AppIcon } from "@/components/ui/AppIcon"
import { CassetteTape } from "lucide-react"

const MOCK_JOBS = [
    { id: 8821, name: 'Archive_Project_X', type: 'backup' as const, status: 'running' as const, progress: 45, created_at: new Date().toISOString(), used: '1.2 TB', total: '2.8 TB', duration: '00:14:22', source: '/mnt/.../production', dest: '/dev/st0', tapes: ['A00124L8'] },
    { id: 8820, name: 'Restore_Alpha', type: 'restore' as const, status: 'completed' as const, progress: 100, created_at: new Date(Date.now() - 12 * 60 * 60 * 1000).toISOString(), used: '2.4 TB', total: '2.4 TB', duration: '04:12:05', source: '/dev/st0', dest: '/mnt/.../alpha', tapes: ['A00125L8', 'B00451L7'] },
    { id: 8819, name: 'TapeOps_Cleanup', type: 'backup' as const, status: 'failed' as const, progress: 12, created_at: new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString(), used: '0.3 TB', total: '2.5 TB', duration: '00:02:45', source: 'System', dest: 'Library', error: 'Hardware Timeout', tapes: [] },
    { id: 8822, name: 'Weekly_Backup', type: 'backup' as const, status: 'pending' as const, progress: 0, created_at: new Date().toISOString(), used: '0 TB', total: '4.2 TB', duration: '--:--:--', source: '/mnt/.../2023', dest: '/dev/st1', tapes: ['C99102L6'] },
];

interface ExtendedJob extends Job {
    used?: string;
    total?: string;
    duration?: string;
    source?: string;
    dest?: string;
    error?: string;
    expanded?: boolean;
}

type JobFilterTab = 'active' | 'all' | 'history';

export default function JobsPage() {
    const [searchParams, setSearchParams] = useSearchParams();
    const { isDemoMode, mockTapes } = useDemoMode();
    const { showToast } = useToast();

    const initialTabParam = (searchParams.get('tab') || '').toLowerCase();
    const initialTab: JobFilterTab =
        initialTabParam === 'all' ? 'all' : initialTabParam === 'history' ? 'history' : 'active';

    const [jobs, setJobs] = useState<ExtendedJob[]>([]);
    const [jobCounts, setJobCounts] = useState<{ active: number; history: number; all: number }>({
        active: 0,
        history: 0,
        all: 0,
    });
    const [totalEntries, setTotalEntries] = useState(0);
    const [loading, setLoading] = useState(!isDemoMode);
    const [error, setError] = useState<string | null>(null);
    const [cancellingJobId, setCancellingJobId] = useState<number | null>(null);
    const [showCreateWizard, setShowCreateWizard] = useState(searchParams.get('action') === 'create');
    const [jobLogs, setJobLogs] = useState<Record<number, Array<string | { timestamp?: string; level?: string; message?: string }>>>({});
    const [statusFilter, setStatusFilter] = useState<JobFilterTab>(initialTab);
    const [currentPage, setCurrentPage] = useState(1);
    const jobsPerPage = 25;
    const jobsRef = useRef<ExtendedJob[]>([]);
    const jobLogsRef = useRef<Record<number, Array<string | { timestamp?: string; level?: string; message?: string }>>>({});
    useEffect(() => {
        jobsRef.current = jobs;
    }, [jobs]);
    useEffect(() => {
        jobLogsRef.current = jobLogs;
    }, [jobLogs]);

    const [confirmModal, setConfirmModal] = useState<{
        isOpen: boolean;
        jobId: number | null;
        jobName: string;
    }>({
        isOpen: false,
        jobId: null,
        jobName: '',
    });

    const [tapes, setTapes] = useState<Tape[]>([]);
    const [selectedTapeBarcode, setSelectedTapeBarcode] = useState<string | null>(null);
    const [selectedTape, setSelectedTape] = useState<Tape | null>(null);

    const tzLabel = getDisplayTimeZone();

    useEffect(() => {
        const paramTab = (searchParams.get('tab') || '').toLowerCase();
        queueMicrotask(() => {
            if (paramTab === 'all' || paramTab === 'history' || paramTab === 'active') {
                setStatusFilter(paramTab);
                setCurrentPage(1);
            }
            if (searchParams.get('action') === 'create') {
                setShowCreateWizard(true);
            }
        });
    }, [searchParams]);

    useEffect(() => {
        if (!selectedTapeBarcode) {
            queueMicrotask(() => setSelectedTape(null));
            return;
        }

        const fetchTape = async () => {
            try {
                if (isDemoMode) {
                    setSelectedTape({
                        barcode: selectedTapeBarcode,
                        alias: `Tape_${selectedTapeBarcode}`,
                        status: 'in_use',
                        location_type: 'drive',
                        drive_id: "0",
                        capacity_bytes: 12000000000000,
                        used_bytes: 4500000000000,
                        type: 'LTO-8',
                        mount_count: 5,
                        error_count: 0,
                        trust_status: 'trusted'
                    } as Tape);
                } else {
                    const existing = tapes.find((t) => t.barcode === selectedTapeBarcode);
                    if (existing) {
                        setSelectedTape(existing);
                        return;
                    }
                    const res = await api.getTapes();
                    if (res.success && res.data) {
                        const found = res.data.tapes.find((t: Tape) => t.barcode === selectedTapeBarcode);
                        if (found) setSelectedTape(found);
                    }
                }
            } catch {
                showToast('Failed to inspect tape details', 'error');
            }
        };
        void fetchTape();
    }, [selectedTapeBarcode, isDemoMode, tapes, showToast]);

    const loadJobs = useCallback(async (silent = false) => {
        if (isDemoMode) {
            const list = MOCK_JOBS.map((j, idx) => ({ ...j, expanded: idx === 0 }));
            setJobs(list);
            setJobCounts({
                active: list.filter((j) => isActiveJobStatus(j.status)).length,
                history: list.filter((j) => isHistoryJobStatus(j.status)).length,
                all: list.length,
            });
            setTotalEntries(list.length);
            setLoading(false);
            return;
        }

        if (!silent && jobsRef.current.length === 0) {
            setLoading(true);
        }
        const offset = (currentPage - 1) * jobsPerPage;
        const res = await api.getJobs(jobsPerPage, offset, statusFilter);
        if (res.success && res.data) {
            const fetchedJobs = res.data.jobs || [];
            setJobs(prev => {
                const prevMap = new Map(prev.map(j => [j.id, j]));
                return fetchedJobs.map((j: Job, idx: number) => ({
                    ...j,
                    expanded: prevMap.get(j.id)?.expanded ?? (prev.length === 0 && idx === 0),
                }));
            });
            const counts = res.data.counts ?? {
                active: fetchedJobs.filter((j) => isActiveJobStatus(j.status)).length,
                history: fetchedJobs.filter((j) => isHistoryJobStatus(j.status)).length,
                all: res.data.total ?? fetchedJobs.length,
            };
            setJobCounts(counts);
            setTotalEntries(res.data.total ?? counts[statusFilter] ?? fetchedJobs.length);
            setError(null);

            const expandedJobs = fetchedJobs.filter((j: Job) =>
                jobsRef.current.find((ej) => ej.id === j.id)?.expanded || (jobsRef.current.length === 0 && j === fetchedJobs[0])
            );
            for (const j of expandedJobs) {
                if (isActiveJobStatus(j.status) || !jobLogsRef.current[j.id]) {
                    void api.getJob(j.id).then((logRes) => {
                        if (logRes.success && logRes.data?.logs) {
                            setJobLogs((prev) => ({ ...prev, [j.id]: logRes.data!.logs }));
                        }
                    });
                }
            }
        } else if (!jobsRef.current.length) {
            setError(res.error || 'Failed to load jobs');
        }
        setLoading(false);
    }, [isDemoMode, currentPage, jobsPerPage, statusFilter]);

    useEffect(() => {
        let cancelled = false;
        queueMicrotask(() => {
            if (!cancelled) {
                void loadJobs();
            }
        });
        if (isDemoMode) {
            return () => {
                cancelled = true;
            };
        }
        const interval = setInterval(() => {
            void loadJobs(true);
        }, 5000);
        return () => {
            cancelled = true;
            clearInterval(interval);
        };
    }, [loadJobs, isDemoMode]);

    useEffect(() => {
        if (isDemoMode) {
            queueMicrotask(() => setTapes(mockTapes));
            return;
        }
        const fetchTapes = async () => {
            try {
                const res = await api.getTapes();
                if (res.success && res.data) {
                    setTapes((res.data.tapes || []).filter((t) => !isPlaceholderTape(t)));
                }
            } catch (e) {
                console.error("Failed to fetch tapes:", e);
            }
        };
        void fetchTapes();
        const interval = setInterval(() => {
            void fetchTapes();
        }, 15000);
        return () => clearInterval(interval);
    }, [isDemoMode, mockTapes]);

    const handleTabChange = (tab: JobFilterTab) => {
        setStatusFilter(tab);
        setCurrentPage(1);
        const next = new URLSearchParams(searchParams);
        next.set('tab', tab);
        next.delete('action');
        setSearchParams(next, { replace: true });
    };

    const toggleExpand = async (id: number) => {
        const isExpanding = !jobs.find(j => j.id === id)?.expanded;
        setJobs(prev => prev.map(job =>
            job.id === id ? { ...job, expanded: !job.expanded } : job
        ));

        if (isExpanding && !isDemoMode) {
            const res = await api.getJob(id);
            if (res.success && res.data?.logs) {
                setJobLogs(prev => ({ ...prev, [id]: res.data!.logs }));
            }
        }
    };

    const handleCancelJob = async (jobId: number) => {
        if (isDemoMode) {
            setJobs(prev => prev.map(job =>
                job.id === jobId ? { ...job, status: 'cancelled' as const } : job
            ));
            showToast(`JOB-${jobId} aborted`, 'info');
            return;
        }

        setCancellingJobId(jobId);
        const res = await api.cancelJob(jobId);
        if (res.success) {
            showToast(`Cancellation requested for JOB-${jobId}`, 'success');
            await loadJobs(true);
        } else {
            showToast(`Failed to abort JOB-${jobId}: ${res.error || 'Unknown error'}`, 'error');
        }
        setCancellingJobId(null);
    };

    const getStatusBadgeClasses = (rawStatus: string) => {
        const st = String(rawStatus || '').toLowerCase();
        if (st === 'running' || st === 'verifying' || st === 'initializing') {
            return "bg-primary/10 text-primary border-primary/25 shadow-[0_0_8px_rgba(25,230,100,0.1)]";
        }
        if (st === 'completed' || st === 'success') {
            return "bg-[#18181b] text-[#d4d4d8] border-[#27272a]";
        }
        if (st === 'warning' || st === 'paused' || st === 'waiting_for_drive' || st === 'queued_waiting_media') {
            return "bg-amber-500/15 text-amber-300 border-amber-500/30";
        }
        if (st === 'failed' || st === 'error') {
            return "bg-destructive/15 text-destructive-text border-destructive/30";
        }
        return "bg-[#18181b] text-[#a1a1aa] border-[#27272a]";
    };

    const displayedJobs = isDemoMode
        ? jobs.filter((job) => {
              if (statusFilter === 'all') return true;
              if (statusFilter === 'active') return isActiveJobStatus(job.status);
              return isHistoryJobStatus(job.status);
          })
        : jobs;

    const totalPages = Math.max(1, Math.ceil((isDemoMode ? displayedJobs.length : totalEntries) / jobsPerPage));
    const activeTotal = isDemoMode ? displayedJobs.length : totalEntries;
    const startIdx = activeTotal === 0 ? 0 : (currentPage - 1) * jobsPerPage + 1;
    const endIdx = isDemoMode ? Math.min(currentPage * jobsPerPage, activeTotal) : Math.min((currentPage - 1) * jobsPerPage + displayedJobs.length, activeTotal);

    return (
        <div className="flex flex-col gap-6">
            {loading ? (
                <div className="flex items-center justify-center h-96">
                    <div className="flex flex-col items-center gap-4">
                        <AppIcon name="sync" className="text-4xl text-primary animate-spin" />
                        <span className="text-muted-foreground font-mono text-sm uppercase tracking-wider">Loading Jobs...</span>
                    </div>
                </div>
            ) : error && jobs.length === 0 ? (
                <div className="flex items-center justify-center h-96">
                    <div className="flex flex-col items-center gap-4 text-center">
                        <AppIcon name="error" className="text-4xl text-destructive-text" />
                        <span className="text-white font-bold">Failed to Load Jobs</span>
                        <span className="text-[#a1a1aa] text-sm">{error}</span>
                        <button
                            type="button"
                            onClick={() => void loadJobs()}
                            className="mt-4 px-4 py-2 bg-primary/10 border border-primary/30 text-primary hover:bg-primary hover:text-black rounded text-sm font-bold transition-all"
                        >
                            Retry
                        </button>
                    </div>
                </div>
            ) : (
                <>
                    <header className="flex items-center justify-between gap-4 flex-wrap mb-2">
                        <div>
                            <h1 className="text-xl font-bold tracking-tight text-white uppercase antialiased">Jobs Management</h1>
                            <div className="flex items-center gap-2 mt-1">
                                <span className="text-[10px] text-[#a1a1aa] font-mono uppercase tracking-widest">
                                    {isDemoMode ? 'Demo Mode' : `Local Node · Times in ${tzLabel}`}
                                </span>
                            </div>
                        </div>
                        <button
                            type="button"
                            onClick={() => setShowCreateWizard(true)}
                            className="flex items-center gap-2 bg-primary hover:bg-green-400 text-black px-4 py-2 rounded text-[10px] font-bold transition-all shadow-[0_4px_12px_rgba(25,230,100,0.25)] uppercase tracking-widest"
                        >
                            <AppIcon name="add" className="text-[18px]" />
                            Queue New Job
                        </button>
                    </header>

                    <div className="flex items-center border-b border-[#27272a] mb-2 px-1 overflow-x-auto">
                        <button
                            type="button"
                            onClick={() => handleTabChange('active')}
                            className={cn(
                                "px-4 py-3 text-[10px] font-bold uppercase tracking-widest border-b-2 transition-colors whitespace-nowrap",
                                statusFilter === 'active' ? "text-primary border-primary" : "text-[#a1a1aa] hover:text-white border-transparent"
                            )}
                        >
                            Active <span className="ml-2 px-1.5 py-0.5 rounded bg-primary/20 text-primary text-[9px]">{jobCounts.active}</span>
                        </button>
                        <button
                            type="button"
                            onClick={() => handleTabChange('all')}
                            className={cn(
                                "px-4 py-3 text-[10px] font-bold uppercase tracking-widest border-b-2 transition-colors whitespace-nowrap",
                                statusFilter === 'all' ? "text-primary border-primary" : "text-[#a1a1aa] hover:text-white border-transparent"
                            )}
                        >
                            All Jobs <span className="ml-2 px-1.5 py-0.5 rounded bg-[#18181b] text-[#a1a1aa] text-[9px]">{jobCounts.all}</span>
                        </button>
                        <button
                            type="button"
                            onClick={() => handleTabChange('history')}
                            className={cn(
                                "px-4 py-3 text-[10px] font-bold uppercase tracking-widest border-b-2 transition-colors whitespace-nowrap",
                                statusFilter === 'history' ? "text-primary border-primary" : "text-[#a1a1aa] hover:text-white border-transparent"
                            )}
                        >
                            History <span className="ml-2 px-1.5 py-0.5 rounded bg-[#18181b] text-[#a1a1aa] text-[9px]">{jobCounts.history}</span>
                        </button>
                    </div>

                    {displayedJobs.length === 0 ? (
                        <div className="flex items-center justify-center h-64 border border-[#27272a] rounded bg-[#121214]/50">
                            <div className="text-center space-y-2">
                                <AppIcon name="inbox" className="text-4xl text-[#a1a1aa]" />
                                <p className="text-[#a1a1aa] text-sm">No {statusFilter === 'all' ? '' : `${statusFilter} `}jobs found</p>
                                {statusFilter !== 'all' && jobCounts.all > 0 && (
                                    <button
                                        type="button"
                                        onClick={() => handleTabChange('all')}
                                        className="text-xs text-primary hover:underline font-bold uppercase tracking-wider"
                                    >
                                        View All {jobCounts.all} Jobs
                                    </button>
                                )}
                            </div>
                        </div>
                    ) : (
                        <div className="border border-[#27272a] rounded overflow-x-auto bg-[#121214]/50">
                            <table className="w-full text-left text-xs border-collapse">
                                <thead className="bg-[#18181b] text-[#a1a1aa] uppercase text-[10px] font-bold tracking-[0.15em] border-b border-[#27272a]">
                                    <tr>
                                        <th className="px-6 py-4 w-32">Job ID</th>
                                        <th className="px-6 py-4 w-40">Type</th>
                                        <th className="px-6 py-4 w-44">Status</th>
                                        <th className="px-6 py-4 w-56">Progress</th>
                                        <th className="px-6 py-4 w-52">Started At ({tzLabel})</th>
                                        <th className="px-6 py-4 w-12 text-right"></th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-[#27272a] bg-[#09090b]/40">
                                    {displayedJobs.map((job) => {
                                        const typeLabel = formatJobTypeLabel(job.job_type || job.type);
                                        const isActive = isActiveJobStatus(job.status);
                                        const logsForJob = jobLogs[job.id] || [];
                                        const timeStr = formatLocalTimestamp(job.started_at || job.created_at);
                                        const isWipeOrFormat = ['tape_wipe', 'tape_format'].includes(String(job.job_type || job.type || '').toLowerCase());

                                        return (
                                            <React.Fragment key={job.id}>
                                                <tr
                                                    onClick={() => void toggleExpand(job.id)}
                                                    className={cn(
                                                        "group hover:bg-white/[0.03] transition-colors border-l-2 cursor-pointer",
                                                        isActive ? "border-l-primary bg-[#18181b]/40" : "border-l-transparent"
                                                    )}
                                                >
                                                    <td className="px-6 py-4 font-mono text-white font-bold">
                                                        <div>JOB-{job.id}</div>
                                                        {job.name && (
                                                            <div className="text-[10px] font-sans font-normal text-[#a1a1aa] truncate max-w-[160px]" title={job.name}>
                                                                {job.name}
                                                            </div>
                                                        )}
                                                    </td>
                                                    <td className="px-6 py-4">
                                                        <div className="flex items-center gap-2 text-white/90">
                                                            <AppIcon
                                                                name={typeLabel.toLowerCase().includes('backup') || typeLabel.toLowerCase().includes('archive')
                                                                    ? 'backup'
                                                                    : typeLabel.toLowerCase().includes('restore')
                                                                      ? 'settings_backup_restore'
                                                                      : 'manufacturing'}
                                                                className={cn(
                                                                    "text-[18px]",
                                                                    isActive ? "text-primary" : "text-[#a1a1aa]"
                                                                )}
                                                            />
                                                            <span className="text-[10px] font-bold uppercase tracking-wider">{typeLabel}</span>
                                                        </div>
                                                    </td>
                                                    <td className="px-6 py-4">
                                                        <span className={cn(
                                                            "inline-flex items-center gap-1.5 rounded px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider border",
                                                            getStatusBadgeClasses(job.status)
                                                        )}>
                                                            {isActive && (
                                                                <span className="relative flex h-1.5 w-1.5">
                                                                    <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-primary opacity-75"></span>
                                                                    <span className="relative inline-flex rounded-full h-1.5 w-1.5 bg-primary"></span>
                                                                </span>
                                                            )}
                                                            {String(job.status || '').replace(/_/g, ' ')}
                                                        </span>
                                                    </td>
                                                    <td className="px-6 py-4">
                                                        <div className="flex items-center gap-3">
                                                            <div className="flex-1 h-1.5 w-full bg-[#18181b] rounded-full overflow-hidden border border-[#27272a]">
                                                                <div
                                                                    className={cn(
                                                                        "h-full rounded-full transition-all duration-500",
                                                                        isActive ? "bg-primary shadow-[0_0_8px_rgba(25,230,100,0.5)]" :
                                                                            (job.status === 'failed' || job.status === 'error') ? "bg-destructive" :
                                                                                job.status === 'warning' ? "bg-amber-400" :
                                                                                    "bg-[#71717a]"
                                                                    )}
                                                                    style={{ width: `${job.progress}%` }}
                                                                ></div>
                                                            </div>
                                                            <span className={cn("font-mono text-[10px] font-bold", isActive ? "text-primary" : "text-[#a1a1aa]")}>{job.progress}%</span>
                                                        </div>
                                                    </td>
                                                    <td className="px-6 py-4 text-[#a1a1aa] font-mono text-[11px]">
                                                        {timeStr}
                                                    </td>
                                                    <td className="px-6 py-4 text-right pr-6">
                                                        <button
                                                            type="button"
                                                            onClick={(e) => {
                                                                e.stopPropagation();
                                                                void toggleExpand(job.id);
                                                            }}
                                                            aria-label={job.expanded ? `Collapse JOB-${job.id}` : `Expand JOB-${job.id}`}
                                                            className="text-[#a1a1aa] hover:text-white transition-transform"
                                                        >
                                                            <AppIcon name="expand_more" className="text-lg transition-transform block" style={{ transform: job.expanded ? 'rotate(180deg)' : 'none' }} />
                                                        </button>
                                                    </td>
                                                </tr>
                                                {job.expanded && (
                                                    <tr className="bg-[#0c0c0e] border-b border-[#27272a]/50">
                                                        <td className="p-0" colSpan={6}>
                                                            <div className="p-6 flex flex-col lg:flex-row gap-8">
                                                                <div className="flex-1 flex flex-col gap-3 min-h-[200px]">
                                                                    <div className="flex items-center justify-between">
                                                                        <div className="flex items-center gap-2 px-1">
                                                                            <AppIcon name="terminal" className="text-[#a1a1aa] text-[16px]" />
                                                                            <span className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em]">Execution Trace</span>
                                                                            {isActive && (
                                                                                <>
                                                                                    <div className="size-1 rounded-full bg-[#27272a] mx-1"></div>
                                                                                    <span className="text-[9px] text-primary font-mono tracking-widest animate-pulse">LIVE</span>
                                                                                </>
                                                                            )}
                                                                        </div>
                                                                        <button
                                                                            type="button"
                                                                            onClick={(e) => {
                                                                                e.stopPropagation();
                                                                                const lines = logsForJob.map((log) =>
                                                                                    typeof log === 'string'
                                                                                        ? log
                                                                                        : `${formatLocalTimestamp(log.timestamp)} [${log.level || 'info'}] ${log.message}`
                                                                                );
                                                                                const blob = new Blob(
                                                                                    [lines.join('\n') || `JOB-${job.id} (${job.name}) - Status: ${job.status}`],
                                                                                    { type: 'text/plain;charset=utf-8' }
                                                                                );
                                                                                const url = URL.createObjectURL(blob);
                                                                                const a = document.createElement('a');
                                                                                a.href = url;
                                                                                a.download = `job-${job.id}-logs.txt`;
                                                                                a.click();
                                                                                setTimeout(() => URL.revokeObjectURL(url), 1000);
                                                                            }}
                                                                            className="text-[10px] text-[#a1a1aa] hover:text-white flex items-center gap-1.5 transition-colors font-bold uppercase tracking-widest"
                                                                        >
                                                                            <AppIcon name="download" className="text-[14px]" />
                                                                            Export Log ({tzLabel})
                                                                        </button>
                                                                    </div>
                                                                    <div className="flex-1 bg-black rounded border border-[#27272a] p-4 font-mono text-[11px] text-[#e4e4e7]/90 overflow-y-auto max-h-[220px] custom-scrollbar">
                                                                        {logsForJob.length > 0 ? (
                                                                            logsForJob.map((log, idx: number) => {
                                                                                const msg = typeof log === 'string' ? log : log.message;
                                                                                const logTime = typeof log === 'string'
                                                                                    ? `[${idx + 1}]`
                                                                                    : (log.timestamp ? formatLocalTimestamp(log.timestamp) : `[${idx + 1}]`);
                                                                                return (
                                                                                    <div key={idx} className="flex gap-4 mb-1">
                                                                                        <span className="text-[#a1a1aa] select-none shrink-0">{logTime}</span>
                                                                                        <span className="text-white/90 break-all">{msg}</span>
                                                                                    </div>
                                                                                );
                                                                            })
                                                                        ) : (
                                                                            <div className="text-[#a1a1aa] text-xs py-2">
                                                                                No persisted log lines recorded for JOB-{job.id}. Current status: {job.status}.
                                                                                {job.error_message || job.error ? ` Error: ${job.error_message || job.error}` : ''}
                                                                            </div>
                                                                        )}
                                                                    </div>
                                                                </div>

                                                                <div className="lg:w-48 flex flex-col lg:border-l border-[#27272a] lg:pl-8">
                                                                    <h3 className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] mb-3">Resources</h3>
                                                                    <div className="flex flex-col gap-2">
                                                                        {(job.tapes && job.tapes.length > 0) ? job.tapes.map(barcode => (
                                                                            <button
                                                                                type="button"
                                                                                key={barcode}
                                                                                onClick={(e) => {
                                                                                    e.stopPropagation();
                                                                                    setSelectedTapeBarcode(barcode);
                                                                                }}
                                                                                className="flex items-center gap-2 text-[10px] font-mono p-2 rounded bg-[#18181b] border border-[#27272a] hover:border-primary hover:text-white text-[#e4e4e7] transition-all"
                                                                            >
                                                                                <CassetteTape className="size-3.5 text-primary/70" />
                                                                                {barcode}
                                                                            </button>
                                                                        )) : (
                                                                            <span className="text-xs text-[#a1a1aa] italic">No tapes assigned</span>
                                                                        )}
                                                                    </div>
                                                                </div>

                                                                <div className="lg:w-64 flex flex-col justify-between lg:border-l border-[#27272a] lg:pl-8 gap-4">
                                                                    <div className="space-y-4">
                                                                        <div>
                                                                            <h3 className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] mb-1">Job Name</h3>
                                                                            <div className="text-sm font-mono text-white font-bold tracking-tight break-all">{job.name}</div>
                                                                        </div>
                                                                        <div>
                                                                            <h3 className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] mb-1">Progress</h3>
                                                                            <div className="text-2xl font-mono text-white font-bold tracking-tighter">
                                                                                {job.progress}<span className="text-xs text-[#a1a1aa] tracking-normal font-normal">%</span>
                                                                            </div>
                                                                        </div>
                                                                    </div>
                                                                    <div className="flex flex-col gap-2.5">
                                                                        {!isWipeOrFormat && (
                                                                            <>
                                                                                {job.status === 'paused' ? (
                                                                                    <button
                                                                                        type="button"
                                                                                        onClick={async (e) => {
                                                                                            e.stopPropagation();
                                                                                            const res = await api.post(`/api/jobs/${job.id}/resume`, {});
                                                                                            if (res.success) {
                                                                                                showToast(`Resumed JOB-${job.id}`, 'success');
                                                                                                await loadJobs(true);
                                                                                            } else {
                                                                                                showToast(res.error || 'Failed to resume job', 'error');
                                                                                            }
                                                                                        }}
                                                                                        className="flex items-center justify-center gap-2 w-full px-4 py-2.5 rounded bg-primary/10 border border-primary/30 text-primary hover:bg-primary/20 transition-all text-[10px] font-bold uppercase tracking-widest"
                                                                                    >
                                                                                        <AppIcon name="play_arrow" className="text-[16px]" />
                                                                                        Resume Job
                                                                                    </button>
                                                                                ) : (
                                                                                    <button
                                                                                        type="button"
                                                                                        onClick={async (e) => {
                                                                                            e.stopPropagation();
                                                                                            const res = await api.post(`/api/jobs/${job.id}/pause`, {});
                                                                                            if (res.success) {
                                                                                                showToast(`Paused JOB-${job.id}`, 'info');
                                                                                                await loadJobs(true);
                                                                                            } else {
                                                                                                showToast(res.error || 'Failed to pause job', 'error');
                                                                                            }
                                                                                        }}
                                                                                        disabled={job.status !== 'running'}
                                                                                        className="flex items-center justify-center gap-2 w-full px-4 py-2.5 rounded bg-[#18181b] border border-[#27272a] text-[#a1a1aa] hover:text-white transition-all text-[10px] font-bold uppercase tracking-widest disabled:opacity-30 disabled:cursor-not-allowed"
                                                                                    >
                                                                                        <AppIcon name="pause" className="text-[16px]" />
                                                                                        Pause Job
                                                                                    </button>
                                                                                )}
                                                                                <button
                                                                                    type="button"
                                                                                    onClick={(e) => {
                                                                                        e.stopPropagation();
                                                                                        setConfirmModal({
                                                                                            isOpen: true,
                                                                                            jobId: job.id,
                                                                                            jobName: job.name || `JOB-${job.id}`,
                                                                                        });
                                                                                    }}
                                                                                    disabled={cancellingJobId === job.id || !isActive}
                                                                                    className="flex items-center justify-center gap-2 w-full px-4 py-2.5 rounded border border-destructive/40 text-destructive-text hover:bg-destructive hover:text-white transition-all text-[10px] font-bold uppercase tracking-widest disabled:opacity-30 disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-destructive-text"
                                                                                >
                                                                                    <AppIcon name={cancellingJobId === job.id ? 'sync' : 'cancel'} className={cn("text-[16px]", cancellingJobId === job.id && "animate-spin")} />
                                                                                    {cancellingJobId === job.id ? 'Aborting...' : 'Abort Job'}
                                                                                </button>
                                                                            </>
                                                                        )}
                                                                    </div>
                                                                </div>
                                                            </div>
                                                        </td>
                                                    </tr>
                                                )}
                                            </React.Fragment>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    )}

                    <div className="flex items-center justify-between mt-2 text-[10px] text-[#a1a1aa] font-mono uppercase tracking-widest px-1">
                        <div>Showing {startIdx}-{endIdx} of {activeTotal} entries</div>
                        <div className="flex gap-2">
                            <button
                                type="button"
                                onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
                                disabled={currentPage <= 1}
                                className="px-3 py-1.5 rounded bg-[#121214] border border-[#27272a] hover:bg-[#18181b] hover:text-white disabled:opacity-30 transition-all font-bold"
                            >
                                Prev
                            </button>
                            <button
                                type="button"
                                onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))}
                                disabled={currentPage >= totalPages}
                                className="px-3 py-1.5 rounded bg-[#121214] border border-[#27272a] hover:bg-[#18181b] hover:text-white disabled:opacity-30 transition-all font-bold"
                            >
                                Next
                            </button>
                        </div>
                    </div>
                </>
            )}

            <CreateJobWizard
                isOpen={showCreateWizard}
                tapes={tapes}
                onClose={() => {
                    setShowCreateWizard(false);
                    if (searchParams.get('action') === 'create') {
                        const next = new URLSearchParams(searchParams);
                        next.delete('action');
                        setSearchParams(next, { replace: true });
                    }
                }}
                onSuccess={() => {
                    void loadJobs(true);
                }}
            />

            <ConfirmationModal
                isOpen={confirmModal.isOpen}
                onClose={() => setConfirmModal({ isOpen: false, jobId: null, jobName: '' })}
                onConfirm={() => confirmModal.jobId && void handleCancelJob(confirmModal.jobId)}
                title={`Abort JOB-${confirmModal.jobId ?? ''}`}
                message={`Are you sure you want to abort JOB-${confirmModal.jobId ?? ''} (${confirmModal.jobName})? This operation cannot be reversed and may leave the active media in an intermediate state.`}
                variant="danger"
                confirmText={`Abort JOB-${confirmModal.jobId ?? ''}`}
            />

            <ContextPanel
                tape={selectedTape}
                isOpen={!!selectedTape}
                onClose={() => setSelectedTapeBarcode(null)}
                showViewAction={true}
            />
        </div>
    );
}
