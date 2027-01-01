import type { Tape } from './api';

const ltoMediaBySuffix: Partial<Record<string, { generation: string; capacityBytes: number }>> = {
    L5: { generation: 'LTO-5', capacityBytes: 1_500_000_000_000 },
    L6: { generation: 'LTO-6', capacityBytes: 2_500_000_000_000 },
    L7: { generation: 'LTO-7', capacityBytes: 6_000_000_000_000 },
    L8: { generation: 'LTO-8', capacityBytes: 12_000_000_000_000 },
    L9: { generation: 'LTO-9', capacityBytes: 18_000_000_000_000 },
    M8: { generation: 'LTO-8', capacityBytes: 9_000_000_000_000 },
};

export function getLtoTapeMedia(barcode: string | null | undefined) {
    return ltoMediaBySuffix[(barcode || '').trim().slice(-2).toUpperCase()];
}

export type TapeCandidate = Omit<Partial<Tape>, 'status'> & {
    status?: string;
    is_placeholder?: boolean;
    is_cleaning?: boolean;
    type?: string;
    media_type?: string;
    is_cleaning_media?: boolean;
};

export function isCleaningBarcode(barcode: string | null | undefined): boolean {
    const clean = String(barcode || '').trim().toUpperCase();
    if (!clean) return false;
    return clean.startsWith('CLN') || /CU$|CLN$|CLEAN$/.test(clean);
}

export function isCleaningTape(tape: TapeCandidate | null | undefined): boolean {
    if (!tape) return false;
    return Boolean(tape.is_cleaning_tape || tape.is_cleaning || tape.is_cleaning_media || isCleaningBarcode(tape.barcode)
        || [tape.type, tape.media_type, tape.status].some(value =>
            ['cleaning', 'cleaning tape', 'cleaning cartridge', 'cleaner'].includes(String(value).trim().toLowerCase())));
}

export function isPlaceholderTape(tape: TapeCandidate | null | undefined): boolean {
    if (!tape) return true;
    const barcode = String(tape.barcode || '').trim();
    return Boolean(tape.is_placeholder || !barcode || String(tape.status || '').toLowerCase() === 'empty');
}

export function isEligibleDataTape(
    tape: TapeCandidate | null | undefined,
    mode: 'write' | 'read' | 'recovery' = 'write'
): boolean {
    if (isPlaceholderTape(tape) || isCleaningTape(tape)) return false;
    const status = String(tape?.status || '').toLowerCase();
    if (status === 'error' || status === 'offline' || status === 'empty') return false;
    if (mode === 'recovery') {
        return true;
    }
    if (mode === 'read') {
        const hasData = (tape?.used_bytes || 0) > 0 || Boolean(tape?.ltfs_formatted);
        return hasData && (status === 'available' || status === 'in_use' || status === 'full' || status === 'online' || status === 'busy' || status.startsWith('drive'));
    }
    return status === 'available' || status === 'in_use' || status === 'full' || status === 'online';
}

export function validateTapeForOperation(
    barcode: string,
    tapes: Array<Partial<Tape> & { is_placeholder?: boolean; is_cleaning?: boolean }>,
    mode: 'write' | 'read' | 'recovery'
): string | null {
    const clean = barcode.trim();
    if (!clean) return 'Tape barcode is required.';
    if (isCleaningBarcode(clean)) {
        return `Cleaning cartridge ${clean} cannot be used for ${mode === 'write' ? 'backup or archive' : 'verify, restore, or recovery'} operations.`;
    }
    const found = tapes.find((t) => String(t.barcode || '').trim().toUpperCase() === clean.toUpperCase());
    if (found) {
        if (isPlaceholderTape(found)) {
            return 'Empty drive placeholders cannot be selected as media.';
        }
        if (isCleaningTape(found)) {
            return `Cleaning cartridge ${found.barcode} cannot be used for ${mode === 'write' ? 'backup or archive' : 'verify, restore, or recovery'} operations.`;
        }
        const status = String(found.status || '').toLowerCase();
        if (status === 'offline' || status === 'error') {
            return `Tape ${found.barcode} is currently ${status} and cannot be selected.`;
        }
    }
    return null;
}
