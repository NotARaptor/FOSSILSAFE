import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import TapesPage from '../pages/TapesPage'
import EquipmentPage from '../pages/EquipmentPage'
import JobsPage from '../pages/JobsPage'
import CreateJobWizard from '../components/CreateJobWizard'
import { ContextPanel } from '../components/ContextPanel'
import { ToastProvider } from '../contexts/ToastContext'
import { api, Job, Tape } from '../lib/api'

vi.mock('../lib/demoModeData', () => ({
  useDemoMode: () => ({
    isDemoMode: false,
    mockTapes: [],
    mockStats: {},
    mockDrives: [],
    mockJobs: [],
  }),
}))

vi.mock('../contexts/socketStore', () => ({
  useSocket: () => ({
    socket: {
      on: vi.fn(),
      off: vi.fn(),
    },
    isConnected: true,
  }),
}))

function wrap(ui: React.ReactNode, initialEntries: string[] = ['/']) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <ToastProvider>{ui}</ToastProvider>
    </MemoryRouter>
  )
}

describe('Drive-only inventory, equipment status, context actions, and jobs views', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'getSystemStats').mockResolvedValue({
      success: true,
      data: {
        cpu_percent: 5,
        ram_percent: 15,
        cache_disk_percent: 10,
        total_capacity_bytes: 6000000000000,
        used_capacity_bytes: 0,
        tapes_online: 1,
        total_slots: 0,
        mailslot_enabled: false,
        mailslot_count: 0,
        library_info: {
          name: 'IBM ULTRIUM-HH7',
          drive_only: true,
          drives: 1,
          slots: 0,
        },
      },
    })
    vi.spyOn(api, 'getDriveHealth').mockResolvedValue({
      success: true,
      data: {
        drives: [{ id: '0', type: 'LTO-7', status: 'in_use', current_tape: 'LT0007L7', cleaning_needed: false }],
      },
    })
    vi.spyOn(api, 'getPredictiveDriveHealth').mockResolvedValue({
      success: true,
      data: { data: {} },
    })
  })

  it('shows MANUAL BARCODE input on TapesPage when drive-only inventory is empty and populated', async () => {
    vi.spyOn(api, 'getTapes').mockResolvedValueOnce({ success: true, data: { tapes: [] } })
    const { unmount } = wrap(<TapesPage />)
    await waitFor(() => {
      expect(screen.getByPlaceholderText('MANUAL BARCODE')).toBeTruthy()
    })
    unmount()

    vi.spyOn(api, 'getTapes').mockResolvedValueOnce({
      success: true,
      data: {
        tapes: [
          {
            barcode: 'LT0007L7',
            alias: 'LT0007L7',
            status: 'available',
            location_type: 'drive',
            drive_id: '0',
            capacity_bytes: 6000000000000,
            used_bytes: 0,
            mount_count: 2,
          },
        ],
      },
    })
    wrap(<TapesPage />)
    await waitFor(() => {
      expect(screen.getByPlaceholderText('MANUAL BARCODE')).toBeTruthy()
    })
  })

  it('treats in_use standalone drive as Online / Loaded on EquipmentPage', async () => {
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: [] } })
    wrap(<EquipmentPage />)
    await waitFor(() => {
      expect(screen.getByText('Standalone Drive')).toBeTruthy()
    })
    expect(screen.queryByText(/OFFLINE/i)).toBeNull()
    expect(screen.getAllByText(/Online/i).length).toBeGreaterThan(0)
  })

  it('renders and triggers Initialize Tape button inside ContextPanel', async () => {
    const onInitialize = vi.fn()
    vi.spyOn(api, 'getTapeManifest').mockResolvedValue({ success: true, data: { manifest: { files: [] } } })
    vi.spyOn(api, 'getTapeAlerts').mockResolvedValue({ success: true, data: { alerts: [] } })
    const tape: Tape = {
      barcode: 'LT0007L7',
      status: 'available',
      location_type: 'drive',
      capacity_bytes: 6000000000000,
      used_bytes: 0,
      mount_count: 1,
    }
    wrap(
      <ContextPanel
        tape={tape}
        isOpen={true}
        onClose={vi.fn()}
        onInitialize={onInitialize}
      />
    )
    const btn = await screen.findByRole('button', { name: /Initialize Tape/i })
    fireEvent.click(btn)
    expect(onInitialize).toHaveBeenCalledWith('LT0007L7')
  })

  it('refreshes verification logs on status transition, exports full logs, and shows Restore tab', async () => {
    const job: Job = {
      id: 77,
      name: 'Verify LT0007L7',
      job_type: 'verification',
      status: 'failed',
      progress: 100,
      created_at: '2026-12-24T10:00:00Z',
      started_at: '2026-12-24T10:00:01Z',
      status_message: 'Verification failed: 0 verified, 0 unverified, 0 missing, 1 failed (0 scanned).',
    }
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: [] } })
    vi.spyOn(api, 'getJobs').mockResolvedValue({
      success: true,
      data: {
        jobs: [job],
        total: 1,
        counts: { active: 0, history: 1, all: 1 },
      },
    })
    const getJobSpy = vi.spyOn(api, 'getJob').mockResolvedValue({
      success: true,
      data: {
        job,
        logs: [{ timestamp: '2026-12-24T10:00:02Z', level: 'error', message: 'No usable cartridge in drive' }],
      },
    })
    vi.spyOn(api, 'getVerificationReports').mockResolvedValue({
      success: true,
      data: [
        {
          id: 9,
          job_id: 77,
          tape_barcode: 'LT0007L7',
          files_checked: 0,
          files_verified: 0,
          files_unverified: 0,
          files_missing: 0,
          files_failed: 1,
          failure_details: [{ reason: 'tape_operation_error', error: 'No usable cartridge in drive' }],
        },
      ],
    })
    vi.spyOn(api, 'getRestoreJobs').mockResolvedValue({
      success: true,
      data: {
        jobs: [
          {
            id: 3,
            status: 'completed',
            destination: '/mnt/restore',
            tapes: ['LT0007L7'],
            files_total: 10,
            files_restored: 10,
            created_at: '2026-12-24T11:00:00Z',
          },
        ],
      },
    })

    const origCreate = Object.getOwnPropertyDescriptor(URL, 'createObjectURL')
    const origRevoke = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL')
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true, writable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true, writable: true })

    try {
      wrap(<JobsPage />, ['/jobs?tab=all'])
      await waitFor(() => {
        expect(screen.getByText('JOB-77')).toBeTruthy()
        expect(screen.getByText(/Verification Report/i)).toBeTruthy()
        expect(screen.getAllByText(/No usable cartridge in drive/i).length).toBeGreaterThan(0)
      })

      const exportBtn = screen.getByRole('button', { name: /Export Log/i })
      fireEvent.click(exportBtn)
      await waitFor(() => {
        expect(getJobSpy).toHaveBeenCalledWith(77, 50000)
      })

      const restoreTab = screen.getByRole('button', { name: /Restore/i })
      fireEvent.click(restoreTab)
      await waitFor(() => {
        expect(screen.getByText('RST-3')).toBeTruthy()
        expect(screen.getByText('/mnt/restore')).toBeTruthy()
      })
    } finally {
      if (origCreate) Object.defineProperty(URL, 'createObjectURL', origCreate)
      else delete (URL as unknown as Record<string, unknown>).createObjectURL
      if (origRevoke) Object.defineProperty(URL, 'revokeObjectURL', origRevoke)
      else delete (URL as unknown as Record<string, unknown>).revokeObjectURL
    }
  })

  it('refetches execution trace when an expanded job transitions from running with empty logs to failed', async () => {
    const runningJob: Job = {
      id: 88,
      name: 'Backup LT0007L7',
      job_type: 'backup',
      status: 'running',
      progress: 10,
      created_at: '2026-12-24T12:00:00Z',
      started_at: '2026-12-24T12:00:01Z',
    }
    const failedJob: Job = {
      ...runningJob,
      status: 'failed',
      progress: 100,
      error_message: 'No usable cartridge in drive',
    }
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: [] } })
    vi.spyOn(api, 'getJobs')
      .mockResolvedValueOnce({
        success: true,
        data: { jobs: [runningJob], total: 1, counts: { active: 1, history: 0, all: 1 } },
      })
      .mockResolvedValue({
        success: true,
        data: { jobs: [failedJob], total: 1, counts: { active: 0, history: 1, all: 1 } },
      })
    const getJobSpy = vi.spyOn(api, 'getJob')
      .mockResolvedValueOnce({ success: true, data: { job: runningJob, logs: [] } })
      .mockResolvedValueOnce({
        success: true,
        data: {
          job: failedJob,
          logs: [{ timestamp: '2026-12-24T12:00:03Z', level: 'error', message: 'Tape ejected unexpectedly' }],
        },
      })

    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      wrap(<JobsPage />, ['/jobs?tab=all'])
      await waitFor(() => {
        expect(screen.getByText('JOB-88')).toBeTruthy()
        expect(getJobSpy).toHaveBeenCalledTimes(1)
      })
      await vi.advanceTimersByTimeAsync(5100)
      await waitFor(() => {
        expect(getJobSpy).toHaveBeenCalledTimes(2)
        expect(screen.getByText('Tape ejected unexpectedly')).toBeTruthy()
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('renders preflight total_size and dynamic detected_generation in CreateJobWizard', async () => {
    vi.spyOn(api, 'getSources').mockResolvedValue({ success: true, data: { sources: [] } })
    vi.spyOn(api, 'estimatePathSize').mockResolvedValue({
      success: true,
      data: { total_size: 4096, file_count: 1 },
    })
    vi.spyOn(api, 'getHooks').mockResolvedValue({ success: true, data: { pre: [], post: [] } })
    vi.spyOn(api, 'runPreflight').mockResolvedValue({
      success: true,
      data: { result: { valid: true } },
    })
    vi.spyOn(api, 'runDryRun').mockResolvedValue({
      success: true,
      data: {
        result: {
          valid: true,
          estimates: {
            total_size: 1048576,
            detected_generation: 'LTO-7',
            tapes_needed_compressed: 1,
            available_tapes: 1,
            sufficient_tapes: true,
          },
        },
      },
    })

    const tapes: Tape[] = [
      {
        barcode: 'LT0007L7',
        status: 'available',
        location_type: 'drive',
        capacity_bytes: 6000000000000,
        used_bytes: 0,
        ltfs_formatted: true,
      },
    ]

    wrap(<CreateJobWizard isOpen={true} onClose={vi.fn()} tapes={tapes} />)
    fireEvent.click(screen.getByRole('button', { name: /Backup/i }))
    fireEvent.click(screen.getByRole('button', { name: /^Next$/i }))

    fireEvent.click(await screen.findByRole('button', { name: /Filesystem \/ Path/i }))
    fireEvent.change(screen.getByPlaceholderText('//server/share or /local/path'), {
      target: { value: '/data/sample' },
    })
    fireEvent.click(screen.getByRole('button', { name: /^Next$/i }))

    const tapeBtn = await screen.findByText('LT0007L7')
    fireEvent.click(tapeBtn)
    fireEvent.click(screen.getByRole('button', { name: /^Next$/i }))

    await screen.findByText(/Post-Execution Hook/i)
    fireEvent.click(screen.getByRole('button', { name: /^Next$/i }))

    await waitFor(() => {
      expect(screen.getByText(/1(\.00?)?\s*MB/i)).toBeTruthy()
      expect(screen.getByText('1 LTO-7 Tapes')).toBeTruthy()
    })
    expect(screen.queryByText(/LTO-8 Tapes/i)).toBeNull()
  })
})
