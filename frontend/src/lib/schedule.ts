export type ScheduleFrequency = 'daily' | 'weekly' | 'custom';

export interface ParsedCron {
    frequency: ScheduleFrequency;
    time: string;
    dayOfWeek: string;
    customCron: string;
}

const VALID_DAYS = new Set(['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']);

export function parseCronToForm(cron: string | undefined | null): ParsedCron {
    const trimmed = String(cron || '').trim();
    if (!trimmed) {
        return { frequency: 'daily', time: '02:00', dayOfWeek: 'mon', customCron: '0 2 * * *' };
    }

    const parts = trimmed.split(/\s+/);
    if (parts.length === 5) {
        const [m, h, dom, mon, dow] = parts;
        const mNum = /^\d+$/.test(m) ? Number(m) : -1;
        const hNum = /^\d+$/.test(h) ? Number(h) : -1;
        const numericTime = mNum >= 0 && mNum <= 59 && hNum >= 0 && hNum <= 23;
        if (numericTime && dom === '*' && mon === '*') {
            const hh = String(hNum).padStart(2, '0');
            const mm = String(mNum).padStart(2, '0');
            if (dow === '*') {
                return { frequency: 'daily', time: `${hh}:${mm}`, dayOfWeek: 'mon', customCron: trimmed };
            }
            const lowDow = dow.toLowerCase();
            if (VALID_DAYS.has(lowDow)) {
                return { frequency: 'weekly', time: `${hh}:${mm}`, dayOfWeek: lowDow, customCron: trimmed };
            }
        }
    }

    return {
        frequency: 'custom',
        time: '02:00',
        dayOfWeek: 'mon',
        customCron: trimmed,
    };
}

export function buildCronFromForm(
    frequency: ScheduleFrequency,
    time: string,
    dayOfWeek: string,
    customCron: string
): string {
    if (frequency === 'custom') return customCron.trim();
    const [hourStr, minuteStr] = time.split(':');
    const h = Math.min(23, Math.max(0, Number.parseInt(hourStr, 10) || 0));
    const m = Math.min(59, Math.max(0, Number.parseInt(minuteStr, 10) || 0));
    if (frequency === 'daily') return `${m} ${h} * * *`;
    if (frequency === 'weekly') return `${m} ${h} * * ${dayOfWeek}`;
    return customCron.trim() || '* * * * *';
}

export interface ScheduleSourceLike {
    source_type?: string | null;
    type?: string | null;
}

export function getSourceType(source: ScheduleSourceLike | null | undefined): string {
    return String(source?.source_type || source?.type || 'smb').toLowerCase();
}

const SUPPORTED_SCHEDULE_SOURCE_TYPES = new Set(['smb', 'local', 'nfs']);

export function isScheduleSupportedSource(source: ScheduleSourceLike | null | undefined): boolean {
    return SUPPORTED_SCHEDULE_SOURCE_TYPES.has(getSourceType(source));
}
