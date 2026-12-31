/**
 * Shared formatting, timestamp, and job state normalization utilities.
 */

export const ACTIVE_JOB_STATUSES = new Set([
    'running',
    'pending',
    'queued',
    'waiting_for_tape',
    'waiting_for_drive',
    'queued_waiting_media',
    'pausing',
    'paused',
    'resuming',
    'blocked',
    'initializing',
    'verifying',
    'cancelling',
    'cancel_requested',
]);

export const HISTORY_JOB_STATUSES = new Set([
    'completed',
    'completed_with_warnings',
    'completed_with_errors',
    'failed',
    'aborted',
    'error',
    'warning',
    'cancelled',
]);

const PAUSABLE_JOB_TYPES = new Set(['backup', 'archive']);

export function isPausableJobType(jobType: unknown): boolean {
    return PAUSABLE_JOB_TYPES.has(String(jobType || '').trim().toLowerCase());
}

export function isByteProgressJobType(jobType: unknown): boolean {
    const t = String(jobType || '').trim().toLowerCase();
    return t === 'backup' || t === 'archive' || t === 'restore' || t === 'tape_restore' || t === 'duplicate';
}

export function getJobDisplayProgress(job: {
    status?: unknown;
    progress?: number;
    status_message?: string;
    progress_state?: string;
    job_type?: string;
    type?: string;
}): { percent: number; label: string; isFinalizing: boolean; isIndeterminate: boolean } {
    const status = normalizeJobStatus(job.status);
    const active = isActiveJobStatus(status);
    const raw = Math.max(0, Math.min(100, Math.round(Number(job.progress ?? 0))));
    const jobType = normalizeJobType(job);
    const isByteJob = isByteProgressJobType(jobType);
    const phase = String(job.progress_state || '').trim().toLowerCase();
    const msg = String(job.status_message || '').trim();

    if (!active) {
        return {
            percent: status === 'completed' || status === 'completed_with_warnings' || status === 'warning' ? 100 : raw,
            label: `${raw}%`,
            isFinalizing: false,
            isIndeterminate: false,
        };
    }

    const finalizingPhase = ['verifying', 'writing_catalog', 'flushing_ltfs', 'unloading', 'finalizing', 'finalizing_catalog', 'post_hook'].includes(phase);
    if (raw >= 100 || finalizingPhase) {
        return {
            percent: 99,
            label: msg ? '99%' : 'Finalizing…',
            isFinalizing: true,
            isIndeterminate: true,
        };
    }

    if (!isByteJob && raw === 0) {
        return {
            percent: 0,
            label: msg ? 'Working…' : 'Running…',
            isFinalizing: false,
            isIndeterminate: true,
        };
    }

    return {
        percent: raw,
        label: `${raw}%`,
        isFinalizing: false,
        isIndeterminate: false,
    };
}

export function normalizeJobStatus(status: unknown): string {
    return String(status || 'unknown').trim().toLowerCase();
}

export function isActiveJobStatus(status: unknown): boolean {
    return ACTIVE_JOB_STATUSES.has(normalizeJobStatus(status));
}

export function isHistoryJobStatus(status: unknown): boolean {
    return HISTORY_JOB_STATUSES.has(normalizeJobStatus(status));
}

export function normalizeJobType(job: { job_type?: string; type?: string } | null | undefined): string {
    const raw = (job?.job_type || job?.type || '').trim().toLowerCase();
    if (!raw) return 'unknown';
    return raw;
}

const JOB_TYPE_LABELS: Record<string, string> = {
    backup: 'Backup',
    archive: 'Archive',
    restore: 'Restore',
    tape_restore: 'Emergency Restore',
    verify: 'Verification',
    verification: 'Verification',
    duplicate: 'Duplicate',
    reclaim: 'Reclaim',
    tape_wipe: 'Tape Erase',
    tape_format: 'Tape Format',
    tape_move: 'Tape Move',
    tape_export: 'Tape Export',
    tape_import: 'Tape Import',
    diagnostics_run: 'Diagnostics',
    library_force_unload: 'Force Unload',
    library_load: 'Tape Load',
    library_unload: 'Tape Unload',
    health_check: 'Health Check',
    unknown: 'Unknown',
};

export function formatJobTypeLabel(jobOrType: { job_type?: string; type?: string } | string | null | undefined): string {
    const raw = typeof jobOrType === 'string'
        ? (jobOrType.trim().toLowerCase() || 'unknown')
        : normalizeJobType(jobOrType);
    return JOB_TYPE_LABELS[raw] || raw.replace(/_/g, ' ');
}

export function getJobTypeIcon(jobOrType: { job_type?: string; type?: string } | string | null | undefined): string {
    const raw = typeof jobOrType === 'string'
        ? (jobOrType.trim().toLowerCase() || 'unknown')
        : normalizeJobType(jobOrType);
    if (raw === 'backup' || raw === 'archive') return 'cloud_upload';
    if (raw === 'verify' || raw === 'verification') return 'verified';
    if (raw === 'restore' || raw === 'tape_restore') return 'settings_backup_restore';
    if (raw === 'tape_wipe' || raw === 'tape_format') return 'format_underlined';
    if (raw === 'diagnostics_run' || raw === 'health_check') return 'troubleshoot';
    if (raw === 'reclaim') return 'cleaning_services';
    if (raw === 'library_force_unload' || raw === 'library_unload') return 'eject';
    if (raw === 'tape_move' || raw === 'tape_export' || raw === 'tape_import' || raw === 'library_load') return 'swap_horiz';
    return 'manufacturing';
}

export function normalizeRestoreJobRecord(rj: {
    id: number;
    status: string;
    destination?: string;
    tapes?: string[] | string;
    files_total?: number;
    total_files?: number;
    files_restored?: number;
    started_at?: string;
    completed_at?: string;
    created_at?: string;
    error?: string;
    error_message?: string;
    metadata?: Record<string, unknown> | string;
}) {
    let meta: Record<string, unknown> = {};
    if (typeof rj.metadata === 'string') {
        try {
            const parsed = JSON.parse(rj.metadata);
            if (parsed && typeof parsed === 'object') meta = parsed as Record<string, unknown>;
        } catch {
            meta = {};
        }
    } else if (rj.metadata && typeof rj.metadata === 'object') {
        meta = rj.metadata;
    }
    const plan = (meta.plan && typeof meta.plan === 'object' ? meta.plan : {}) as Record<string, unknown>;
    const totalFiles = Number(rj.files_total ?? rj.total_files ?? plan.total_files ?? 0);
    const restoredFiles = Number(rj.files_restored ?? 0);
    const normStatus = normalizeJobStatus(rj.status);
    const progress = totalFiles > 0
        ? Math.min(100, Math.round((restoredFiles / totalFiles) * 100))
        : (normStatus === 'completed' || normStatus === 'completed_with_warnings' ? 100 : 0);
    const rawTapes = Array.isArray(rj.tapes)
        ? rj.tapes
        : Array.isArray(plan.tapes_needed)
          ? (plan.tapes_needed as string[])
          : (typeof rj.tapes === 'string' && rj.tapes ? [rj.tapes] : []);
    return {
        id: rj.id,
        restore_id: rj.id,
        is_restore_record: true,
        name: `Restore to ${rj.destination || 'destination'}`,
        job_type: 'restore',
        type: 'restore' as const,
        status: (normStatus || 'pending') as 'pending' | 'running' | 'completed' | 'failed' | 'cancelled' | 'queued' | 'waiting_for_drive' | 'queued_waiting_media' | 'warning' | 'error' | 'paused' | 'aborted',
        progress,
        created_at: rj.created_at || rj.started_at || new Date().toISOString(),
        started_at: rj.started_at,
        completed_at: rj.completed_at,
        tapes: rawTapes,
        files_written: restoredFiles,
        destination: rj.destination,
        error: rj.error || rj.error_message,
        error_message: rj.error_message || rj.error,
        progress_state: typeof meta.phase === 'string' ? meta.phase : undefined,
        status_message: typeof meta.status_message === 'string' ? meta.status_message : undefined,
        metadata: meta,
    };
}

export function formatStorageBytes(bytes: number | null | undefined): string {
    if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return '0 B';
    const num = Number(bytes);
    if (num <= 0) return '0 B';
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
    const base = 1024;
    const exp = Math.min(units.length - 1, Math.floor(Math.log(num) / Math.log(base)));
    const value = num / Math.pow(base, exp);
    const decimals = exp === 0 ? 0 : value >= 100 ? 1 : 2;
    return `${value.toFixed(decimals)} ${units[exp]}`;
}

export function parseUtcTimestamp(ts: string | null | undefined): Date | null {
    if (!ts || ts === 'Scheduled') return null;
    const trimmed = ts.trim();
    if (!trimmed) return null;
    // Unzoned SQLite timestamps ("YYYY-MM-DD HH:MM:SS") are stored in UTC.
    const hasZone = /[Zz]|[+-]\d{2}:?\d{2}$/.test(trimmed);
    const isoCandidate = hasZone
        ? trimmed
        : `${trimmed.replace(' ', 'T')}Z`;
    const parsed = new Date(isoCandidate);
    if (Number.isNaN(parsed.getTime())) {
        const fallback = new Date(trimmed);
        return Number.isNaN(fallback.getTime()) ? null : fallback;
    }
    return parsed;
}

export function getDisplayTimeZone(): string {
    try {
        return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Local';
    } catch {
        return 'Local';
    }
}

export function formatLocalTimestamp(
    ts: string | null | undefined,
    mode: 'datetime' | 'time' | 'date' = 'datetime'
): string {
    if (!ts) return '—';
    if (ts === 'Scheduled') return 'Scheduled';
    const date = parseUtcTimestamp(ts);
    if (!date) return String(ts);
    if (mode === 'time') {
        return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    }
    if (mode === 'date') {
        return date.toLocaleDateString('en-US', { month: 'short', day: '2-digit', year: 'numeric' });
    }
    return date.toLocaleString([], {
        year: 'numeric',
        month: 'short',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
    });
}
