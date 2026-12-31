import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { getJobDisplayProgress, isActiveJobStatus, isHistoryJobStatus, isPausableJobType, normalizeRestoreJobRecord } from '../lib/format'
import { StagingHealthWidget } from '../components/StagingHealthWidget'
import { LtfsRollbackModal } from '../components/tapes/LtfsRollbackModal'
import { MemoryRouter } from 'react-router-dom'
import { ContextPanel } from '../components/ContextPanel'
import { api, Job, Tape } from '../lib/api'

vi.mock('../lib/api', () => ({
    api: {
        listLtfsGenerations: vi.fn().mockResolvedValue({
            success: true,
            data: {
                barcode: 'TAPE01L6',
                drive: 0,
                device: '/dev/sg1',
                latest_generation: 5,
                generations: [{ generation: 5, timestamp: '2026-12-30 10:00:00', partition: '0', state: 'latest' }],
            },
        }),
        rollbackLtfsIndex: vi.fn(),
        repairLtfsConsistency: vi.fn(),
        getTapeManifest: vi.fn().mockResolvedValue({ success: false, error: 'Database locked' }),
        getTapeAlerts: vi.fn().mockResolvedValue({ success: true, data: { alerts: [] } }),
        downloadTapeManifestPdf: vi.fn().mockResolvedValue({ success: true }),
        downloadTapeManifestCsv: vi.fn().mockResolvedValue({ success: true }),
    },
}))

vi.mock('@/contexts/toastStore', () => ({
    useToast: () => ({ showToast: vi.fn() }),
}))

vi.mock('@/lib/demoModeData', () => ({
    useDemoMode: () => ({ isDemoMode: false }),
}))

describe('Dashboard, jobs progress, and modal state behavior', () => {
    beforeEach(() => {
        vi.clearAllMocks()
    })

    it('caps active jobs at 99% during finalization and handles indeterminate non-byte jobs', () => {
        expect(isActiveJobStatus('waiting_for_tape')).toBe(true)
        expect(isActiveJobStatus('pausing')).toBe(true)
        expect(isHistoryJobStatus('completed_with_warnings')).toBe(true)
        expect(isPausableJobType('backup')).toBe(true)
        expect(isPausableJobType('verification')).toBe(false)

        const fin = getJobDisplayProgress({
            status: 'running',
            progress: 100,
            job_type: 'backup',
            progress_state: 'flushing_ltfs',
            status_message: 'Flushing LTFS index and unmounting HDA044L6...',
        })
        expect(fin.percent).toBe(99)
        expect(fin.isFinalizing).toBe(true)

        const ind = getJobDisplayProgress({ status: 'running', progress: 0, job_type: 'verification' })
        expect(ind.isIndeterminate).toBe(true)
    })

    it('normalizes restore_jobs records for Dashboard and Jobs views', () => {
        const rec = normalizeRestoreJobRecord({
            id: 24,
            status: 'running',
            destination: '/var/lib/fossilsafe/restore',
            files_restored: 1,
            metadata: JSON.stringify({
                phase: 'unloading',
                status_message: 'Ejecting HDA044L6...',
                plan: { total_files: 1, tapes_needed: ['HDA044L6'] },
            }),
        })
        expect(rec.is_restore_record).toBe(true)
        expect(rec.tapes).toEqual(['HDA044L6'])
        expect(rec.progress).toBe(100)
        expect(rec.status_message).toBe('Ejecting HDA044L6...')
        expect(getJobDisplayProgress(rec).percent).toBe(99)
    })

    it('does not show false Underrun Risk alarm for non-streaming direct I/O jobs', () => {
        const directJob: Job = {
            id: 212,
            name: 'small-backup',
            job_type: 'backup',
            status: 'running',
            progress: 50,
            created_at: new Date().toISOString(),
        }
        render(<StagingHealthWidget job={directJob} />)
        expect(screen.getByText('Direct I/O')).toBeTruthy()
        expect(screen.queryByText('Underrun Risk')).toBeNull()
    })

    it('resets LtfsRollbackModal state when switching to a different tape barcode', async () => {
        const { rerender } = render(<LtfsRollbackModal open={true} barcode="TAPE01L6" onClose={vi.fn()} />)
        fireEvent.click(screen.getByText('Inspect Index Generations (Read-Only)'))
        await waitFor(() => expect(screen.getByText('2026-12-30 10:00:00')).toBeTruthy())

        rerender(<LtfsRollbackModal open={true} barcode="TAPE02L6" onClose={vi.fn()} />)
        await waitFor(() => expect(screen.queryByText('2026-12-30 10:00:00')).toBeNull())
    })

    it('surfaces API manifest errors in ContextPanel instead of showing No objects found', async () => {
        const tape: Tape = {
            barcode: 'HDA044L6',
            status: 'available',
            location_type: 'slot',
            slot_number: 1,
        }
        render(
            <MemoryRouter>
                <ContextPanel tape={tape} isOpen={true} onClose={vi.fn()} />
            </MemoryRouter>
        )
        await waitFor(() => expect(api.getTapeManifest).toHaveBeenCalledWith('HDA044L6'))
        await waitFor(() => expect(screen.getByText('Database locked')).toBeTruthy())
    })
})
