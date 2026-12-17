import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import CreateJobWizard from '../components/CreateJobWizard'
import RestorePage from '../pages/RestorePage'
import RestoreWizard from '../components/RestoreWizard'
import { api, SystemInfo, Tape } from '../lib/api'

vi.mock('../lib/demoModeData', () => ({
  useDemoMode: () => ({ isDemoMode: false }),
}))

vi.mock('../contexts/socketStore', () => ({
  useSocket: () => ({ socket: null, isConnected: false }),
}))

const SAMPLE_TAPES = [
  {
    barcode: 'HDA044L6',
    alias: 'DataTape1',
    status: 'available' as const,
    location_type: 'slot' as const,
    slot_number: 1,
    capacity_bytes: 2500000000000,
    used_bytes: 3211264,
    ltfs_formatted: true,
    is_cleaning_tape: false,
  },
  {
    barcode: 'CLN119CU',
    alias: 'Cleaner',
    status: 'available' as const,
    location_type: 'slot' as const,
    slot_number: 16,
    capacity_bytes: 0,
    used_bytes: 0,
    ltfs_formatted: false,
    is_cleaning_tape: true,
    cleaning_remaining_uses: 50,
  },
  {
    barcode: '',
    status: 'offline' as const,
    location_type: 'drive' as const,
    is_placeholder: true,
  } as unknown as Tape,
]

describe('CreateJobWizard safe read & Verify separation', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'getSources').mockResolvedValue({ success: true, data: { sources: [] } })
    vi.spyOn(api, 'getDriveHealth').mockResolvedValue({ success: true, data: { drives: [] } })
    vi.spyOn(api, 'getFilesByTape').mockResolvedValue({ success: true, data: { files: [], count: 0 } })
  })

  it('gives Verify a read-only flow without Initialize Tape, clears state across Back -> Restore, and rejects manual cleaning barcode', async () => {
    const postSpy = vi.spyOn(api, 'post').mockResolvedValue({ success: true, data: { job_id: 301 } })

    render(
      <MemoryRouter>
        <CreateJobWizard isOpen={true} onClose={vi.fn()} tapes={SAMPLE_TAPES} />
      </MemoryRouter>
    )

    // Choose Verify -> Next
    fireEvent.click(screen.getByText('Verify'))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))

    // Cleaning tape and placeholder must not be shown
    expect(screen.getByText('HDA044L6')).toBeInTheDocument()
    expect(screen.queryByText('CLN119CU')).not.toBeInTheDocument()

    // Typing cleaning barcode manually must show error and block Next
    const manualInput = screen.getByLabelText('Enter tape barcode manually')
    fireEvent.change(manualInput, { target: { value: 'CLN119CU' } })
    expect(screen.getByRole('alert')).toHaveTextContent(/Cleaning cartridge CLN119CU/i)
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()

    // Select HDA044L6 -> Next goes directly to read-only confirm (no destination/hooks/preflight/Initialize Tape)
    fireEvent.click(screen.getByText('HDA044L6'))
    expect(screen.queryByText('Initialize Tape')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))

    expect(screen.getByText(/Read-only integrity check/i)).toBeInTheDocument()
    expect(screen.queryByText('Initialize Tape')).not.toBeInTheDocument()

    // Go Back twice to type and switch to Restore -> selectedTape must be cleared!
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByText('Restore'))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect((screen.getByLabelText('Enter tape barcode manually') as HTMLInputElement).value).toBe('')
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()

    // Return to Verify -> HDA044L6 -> Run Verification hits /api/verification/start
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByText('Verify'))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.click(screen.getByText('HDA044L6'))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.click(screen.getByRole('button', { name: 'Run Verification' }))

    await waitFor(() => {
      expect(postSpy).toHaveBeenCalledWith('/api/verification/start', { tapes: ['HDA044L6'] })
    })
  })

  it('CreateJobWizard presents fail-closed archive retention guidance without promising automatic deletion', async () => {
    render(
      <MemoryRouter>
        <CreateJobWizard isOpen={true} onClose={vi.fn()} tapes={SAMPLE_TAPES} />
      </MemoryRouter>
    )

    expect(screen.getByText('Archive (Verified Retention)')).toBeInTheDocument()
    expect(screen.getByText('Archive & verify on tape (Source retained)')).toBeInTheDocument()
    expect(screen.queryByText(/FILES ARE REMOVED/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Delete source/i)).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('Archive (Verified Retention)'))
    expect(await screen.findByText(/automatic source deletion is disabled/i)).toBeInTheDocument()
  })
})

describe('RestorePage & RestoreWizard review safety and ID tracking', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'getSystemStats').mockResolvedValue({ success: true, data: { total_slots: 24 } as SystemInfo })
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: SAMPLE_TAPES } })
    vi.spyOn(api, 'getSystemMounts').mockResolvedValue({
      success: true,
      data: { mounts: [{ id: 'local', name: 'Restore Root', path: '/var/lib/fossilsafe/RestoreCase', type: 'local' }] },
    })
    vi.spyOn(api, 'searchFiles').mockResolvedValue({
      success: true,
      data: {
        total: 2,
        limit: 100,
        offset: 0,
        files: [
          {
            id: 101,
            filename: 'report.txt',
            file_path: '/srv/Data/Report.txt',
            file_size: 65536,
            tape_barcode: 'HDA044L6',
            job_id: 201,
            checksum: 'aaaa1111bbbb2222cccc3333dddd4444',
            created_at: '2026-12-15T10:00:00Z',
          },
          {
            id: 102,
            filename: 'report.txt',
            file_path: '/srv/Data/Report.txt',
            file_size: 65536,
            tape_barcode: 'HDA044L6',
            job_id: 202,
            checksum: 'eeee5555ffff6666gggg7777hhhh8888',
            created_at: '2026-12-16T10:00:00Z',
          },
        ],
      },
    })
  })

  it('distinguishes identical paths across snapshots by ID, preserves path case, labels Run Simulation, and invalidates review on deselection', async () => {
    render(
      <MemoryRouter>
        <RestorePage />
      </MemoryRouter>
    )

    await waitFor(() => expect(screen.getByText(/JOB-201/)).toBeInTheDocument())
    expect(screen.getByText(/JOB-202/)).toBeInTheDocument()
    expect(screen.getAllByText('Multi-Version').length).toBe(2)

    // Select only ID #102 (JOB-202)
    fireEvent.click(screen.getByText(/JOB-202/))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' })) // -> destination
    fireEvent.click(screen.getByRole('button', { name: 'Continue' })) // -> options

    // Enable Simulation Mode -> Continue to Final Review
    const checkboxes = screen.getAllByRole('checkbox')
    // First table header checkbox + 2 row checkboxes + Simulation Mode + Conflict Policy
    const simCheckbox = checkboxes[checkboxes.length - 2]
    fireEvent.click(simCheckbox)
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))

    expect(screen.getByText(/Simulation \(Dry-Run — No Disk Writes\)/)).toBeInTheDocument()
    expect(screen.getByText('/var/lib/fossilsafe/RestoreCase')).toBeInTheDocument()
    expect(screen.getAllByText('64.00 KiB').length).toBeGreaterThanOrEqual(3)
    expect(screen.getByRole('button', { name: /Run Simulation/i })).toBeEnabled()

    // Deselect file while in review -> review invalidated back to selection and Continue disabled
    fireEvent.click(screen.getAllByText(/JOB-202/)[0])
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
  })

  it('RestoreWizard uses unique file IDs for duplicate paths and shows exact mode/case/policy on confirm', async () => {
    const initSpy = vi.spyOn(api, 'initiateRestore').mockResolvedValue({
      success: true,
      data: { restore_id: 77, required_tapes: ['HDA044L6'] },
    })

    render(
      <MemoryRouter>
        <RestoreWizard isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    )

    await waitFor(() => expect(screen.getByText('HDA044L6')).toBeInTheDocument())
    expect(screen.queryByText('CLN119CU')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('HDA044L6'))
    fireEvent.click(screen.getByRole('button', { name: /Proceed to Next Phase/i }))

    await waitFor(() => expect(screen.getByText(/JOB-202/)).toBeInTheDocument())
    fireEvent.click(screen.getByText(/JOB-202/))
    fireEvent.click(screen.getByRole('button', { name: /Proceed to Next Phase/i }))

    fireEvent.click(screen.getByLabelText(/Simulation Mode/i))
    fireEvent.click(screen.getByRole('button', { name: /Proceed to Next Phase/i }))

    expect(screen.getByText('Simulation (No Disk Writes)')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Run Simulation/i }))

    await waitFor(() => {
      expect(initSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          files: [{ id: 102, file_path: '/srv/Data/Report.txt' }],
          simulation_mode: true,
          overwrite: false,
        })
      )
    })
  })
})
