/**
 * Shared formatting, timestamp, and job state normalization utilities.
 */

export const ACTIVE_JOB_STATUSES = new Set([
    'running',
    'pending',
    'queued',
    'waiting_for_drive',
    'queued_waiting_media',
    'pausing',
    'paused',
]);

export const HISTORY_JOB_STATUSES = new Set([
    'completed',
    'failed',
    'error',
    'warning',
    'cancelled',
]);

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
