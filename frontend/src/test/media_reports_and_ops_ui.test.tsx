import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { BarcodeLabelModal } from '../components/tapes/BarcodeLabelModal'
import { LtfsRollbackModal } from '../components/tapes/LtfsRollbackModal'
import { HardwareKeysPanel } from '../components/settings/HardwareKeysPanel'
import { VerifiedMovePanel } from '../components/jobs/VerifiedMovePanel'
import { MediaSearchPanel } from '../components/restore/MediaSearchPanel'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({
    api: {
        generateBarcodeLabelsPdf: vi.fn().mockResolvedValue(undefined),
        listLtfsGenerations: vi.fn().mockResolvedValue({
            success: true,
            data: {
                barcode: 'FS0001L8',
                drive: 0,
                device: '/dev/sg2',
                latest_generation: 2,
                generations: [
                    { generation: 2, timestamp: '2026-12-30 12:00:00', partition: 'b', state: 'latest' },
                    { generation: 1, timestamp: '2026-12-29 12:00:00', partition: 'b', state: 'rollback_point' },
                ],
            },
        }),
        rollbackLtfsIndex: vi.fn().mockResolvedValue({ success: true }),
        repairLtfsConsistency: vi.fn().mockResolvedValue({ success: true }),
        listHardwareKeys: vi.fn().mockResolvedValue({
            success: true,
            data: { keys: [{ key_id: 'hwk-1', label: 'Offsite', provider: 'local', fingerprint: 'abcd1234', status: 'active', created_at: '2026-12-30' }] },
        }),
        generateHardwareKey: vi.fn().mockResolvedValue({ success: true }),
        rotateHardwareKey: vi.fn().mockResolvedValue({ success: true }),
        unlockDriveHardwareKey: vi.fn().mockResolvedValue({ success: true }),
        clearDriveHardwareKey: vi.fn().mockResolvedValue({ success: true }),
        listMoveQuarantine: vi.fn().mockResolvedValue({
            success: true,
            data: { entries: [{ id: 1, job_id: 9, rel_path: 'doc.txt', state: 'QUARANTINED_GRACE_WAIT', grace_remaining_seconds: 3600 }], purge_paused: false, allow_verified_move: false },
        }),
        pauseMovePurge: vi.fn().mockResolvedValue({ success: true }),
        resumeMovePurge: vi.fn().mockResolvedValue({ success: true }),
        rollbackMoveEntry: vi.fn().mockResolvedValue({ success: true }),
        searchMediaAssets: vi.fn().mockResolvedValue({
            success: true,
            data: { assets: [{ id: 7, rel_path: 'reel/shot.mov', tape_barcode: 'FS0001L8', codec: 'prores', width: 3840, height: 2160, duration_sec: 12.5, has_thumbnail: true }], total: 1, limit: 50, offset: 0 },
        }),
    },
}))

describe('Media, reports, and tape operation UI components', () => {
    beforeEach(() => {
        vi.clearAllMocks()
    })

    it('requires a media suffix and submits the selected suffix for a sequential range', async () => {
        const onClose = vi.fn()
        render(<BarcodeLabelModal open={true} onClose={onClose} />)
        const download = screen.getByRole('button', { name: 'Download PDF' })
        expect(download).toBeDisabled()
        fireEvent.change(screen.getByLabelText('Media Suffix'), { target: { value: 'L9' } })
        fireEvent.click(download)
        await waitFor(() => expect(api.generateBarcodeLabelsPdf).toHaveBeenCalledWith(expect.objectContaining({ media_suffix: 'L9' })))
        expect(onClose).toHaveBeenCalled()
    })

    it('gates LtfsRollbackModal rollback button behind typed confirmation', async () => {
        render(<LtfsRollbackModal open={true} barcode="FS0001L8" onClose={vi.fn()} />)
        fireEvent.click(screen.getByText('Inspect Index Generations (Read-Only)'))
        await waitFor(() => expect(screen.getByText('2026-12-29 12:00:00')).toBeTruthy())
        const radios = screen.getAllByRole('radio')
        fireEvent.click(radios[1])
        const btn = screen.getByText('Roll Back Index') as HTMLButtonElement
        expect(btn.disabled).toBe(true)
        fireEvent.change(screen.getByPlaceholderText('ROLLBACK FS0001L8 GEN 1'), {
            target: { value: 'ROLLBACK FS0001L8 GEN 1' },
        })
        expect(btn.disabled).toBe(false)
        fireEvent.click(btn)
        await waitFor(() => expect(api.rollbackLtfsIndex).toHaveBeenCalledWith('FS0001L8', 1, 'ROLLBACK FS0001L8 GEN 1', 0))
    })

    it('renders HardwareKeysPanel metadata without raw secrets', async () => {
        render(<HardwareKeysPanel />)
        await waitFor(() => expect(screen.getByText('hwk-1')).toBeTruthy())
        expect(screen.getByText('Offsite')).toBeTruthy()
        expect(screen.getByText('abcd1234')).toBeTruthy()
    })

    it('renders VerifiedMovePanel disabled safe badge and rollback action', async () => {
        render(<VerifiedMovePanel />)
        await waitFor(() => expect(screen.getByText('doc.txt')).toBeTruthy())
        expect(screen.getByText('Disabled (Safe Default)')).toBeTruthy()
        fireEvent.click(screen.getByText('Rollback'))
        await waitFor(() => expect(api.rollbackMoveEntry).toHaveBeenCalledWith(1))
    })

    it('renders MediaSearchPanel offline preview search results', async () => {
        render(<MediaSearchPanel />)
        fireEvent.click(screen.getByText('Search'))
        await waitFor(() => expect(screen.getByText('reel/shot.mov')).toBeTruthy())
        expect(screen.getByText('prores')).toBeTruthy()
    })
})
