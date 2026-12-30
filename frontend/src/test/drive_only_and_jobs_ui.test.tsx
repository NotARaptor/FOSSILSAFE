import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import TapesPage from '../pages/TapesPage'
import EquipmentPage from '../pages/EquipmentPage'
import JobsPage from '../pages/JobsPage'
import DashboardPage from '../pages/DashboardPage'
import CreateJobWizard from '../components/CreateJobWizard'
import { ContextPanel } from '../components/ContextPanel'
import EraseTapeModal from '../components/tapes/EraseTapeModal'
import SetupWizard from '../pages/SetupWizard'
import { ToastProvider } from '../contexts/ToastContext'
import { AuthProvider } from '../contexts/AuthContext'
import { useAuth } from '../contexts/authStore'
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

  it('prevents Restore tab double-fetch, supports pagination, guards busy Dashboard drag and Equipment actions, and guards EraseTapeModal WORM', async () => {
    // 1. JobsPage Restore tab single fetch with pagination
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: [] } })
    const getRestoreSpy = vi.spyOn(api, 'getRestoreJobs').mockResolvedValue({
      success: true,
      data: {
        jobs: [{ id: 10, status: 'completed', destination: '/var/lib/fossilsafe/restore/out', tapes: ['T1'], files_total: 2, files_restored: 2 }],
        total: 30,
        limit: 25,
        offset: 0,
      },
    })
    const jobsView = wrap(<JobsPage />, ['/jobs?tab=restore'])
    await waitFor(() => expect(screen.getByText('RST-10')).toBeInTheDocument())
    expect(getRestoreSpy).toHaveBeenCalledTimes(1)
    expect(getRestoreSpy).toHaveBeenCalledWith(25, 0)
    expect(screen.getByText(/Showing 1-1 of 30 entries/i)).toBeInTheDocument()
    jobsView.unmount()

    // 2. DashboardPage busy drag guard when an active job is running
    vi.spyOn(api, 'getJobs').mockResolvedValue({
      success: true,
      data: { jobs: [{ id: 99, name: 'Active Backup', status: 'running', progress: 50, created_at: '2026-12-24T12:00:00Z' }] },
    })
    vi.spyOn(api, 'getTapes').mockResolvedValue({
      success: true,
      data: { tapes: [{ barcode: 'T001L6', status: 'available', location_type: 'slot', slot_number: 1 }] },
    })
    const dashView = wrap(<DashboardPage />)
    const slotBtn = await screen.findByRole('button', { name: /Slot 01: T001L6/i })
    expect(slotBtn).toHaveAttribute('draggable', 'false')
    dashView.unmount()

    // 3. EquipmentPage disables rescan & unmount when drive is busy
    vi.spyOn(api, 'getDriveHealth').mockResolvedValue({
      success: true,
      data: { drives: [{ id: '0', type: 'LTO-6', status: 'writing', current_tape: 'T001L6', cleaning_needed: false }] },
    })
    const equipView = wrap(<EquipmentPage />)
    await waitFor(() => expect(screen.getByRole('button', { name: /Re-Scan Bus/i })).toBeDisabled())
    expect(screen.getByRole('button', { name: /Unmount/i })).toBeDisabled()
    equipView.unmount()

    // 4. EraseTapeModal guards WORM-locked media
    const eraseView = render(
      <ToastProvider>
        <EraseTapeModal isOpen={true} onClose={vi.fn()} barcode="WORM01" wormLocked={true} />
      </ToastProvider>
    )
    expect(screen.getByText(/Tape WORM01 is WORM-locked and cannot be erased or formatted/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirm' })).toBeDisabled()
    eraseView.unmount()
  })

  it('deduplicates concurrent AuthContext checkAuth calls and guards SetupWizard zero total progress', async () => {
    const store = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
      setItem: (k: string, v: string) => { store.set(k, String(v)) },
      removeItem: (k: string) => { store.delete(k) },
      clear: () => { store.clear() },
    })

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ success: true, data: { id: 1, username: 'admin', role: 'admin', has_2fa: false } }),
    })
    vi.stubGlobal('fetch', fetchMock)
    const authView = render(
      <AuthProvider>
        <div />
      </AuthProvider>
    )
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    authView.unmount()

    vi.spyOn(api, 'getSetupStatus').mockResolvedValue({ success: true, data: { setup_required: true, setup_mode: 'relaxed' } })
    vi.spyOn(api, 'setup').mockResolvedValue({ success: true, data: { token: 't', username: 'admin', role: 'admin', has_2fa: false } })
    vi.spyOn(api, 'setup2FA').mockResolvedValue({ success: true, data: { secret: 'SEC', provisioning_uri: 'otpauth://totp/test' } })
    vi.spyOn(api, 'enable2FA').mockResolvedValue({ success: true, data: { message: 'ok' } })
    vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
      if (url === '/api/setup/tape-status') {
        return { success: true, data: { has_library: true, count: 1, already_initialized: false, initialized_count: 0 } } as never
      }
      return { success: true, data: { running: true, current: 0, total: 0, last_barcode: null, error: null, complete: false } } as never
    })
    vi.spyOn(api, 'post').mockResolvedValue({ success: true, data: {} } as never)

    wrap(<SetupWizard onComplete={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: /Begin Setup/i }))
    fireEvent.change(screen.getByPlaceholderText('admin'), { target: { value: 'admin' } })
    const pwInputs = screen.getAllByPlaceholderText('••••••••')
    fireEvent.change(pwInputs[0], { target: { value: 'password123' } })
    fireEvent.change(pwInputs[1], { target: { value: 'password123' } })
    fireEvent.click(screen.getByRole('button', { name: /Create Account/i }))
    await waitFor(() => expect(screen.getByPlaceholderText('000 000')).toBeInTheDocument())
    fireEvent.change(screen.getByPlaceholderText('000 000'), { target: { value: '123456' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify & Enable 2FA/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: /Initialize All Tapes/i })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /Initialize All Tapes/i }))
    fireEvent.click(await screen.findByRole('button', { name: /Initialize Tapes/i }))
    await waitFor(() => expect(screen.getByText('0%')).toBeInTheDocument())
    expect(screen.queryByText(/NaN%/)).not.toBeInTheDocument()
  })

  it('clears cached CSRF token on auth transitions and disables Dashboard Unload/Erase on writing/reading drives', async () => {
    const store = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
      setItem: (k: string, v: string) => { store.set(k, String(v)) },
      removeItem: (k: string) => { store.delete(k) },
      clear: () => { store.clear() },
    })

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ success: true, data: { id: 1, username: 'admin', role: 'admin', has_2fa: false } }),
    })
    vi.stubGlobal('fetch', fetchMock)
    const clearCsrfSpy = vi.spyOn(api, 'clearCsrfToken')

    function AuthHarness() {
      const { login, logout } = useAuth()
      return (
        <div>
          <button type="button" onClick={() => login('tok-2', { id: 2, username: 'op', role: 'operator', has_2fa: false })}>
            DoLogin
          </button>
          <button type="button" onClick={() => void logout()}>
            DoLogout
          </button>
        </div>
      )
    }

    const authView = render(
      <AuthProvider>
        <AuthHarness />
      </AuthProvider>
    )
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByRole('button', { name: 'DoLogin' }))
    expect(clearCsrfSpy).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: 'DoLogout' }))
    await waitFor(() => expect(clearCsrfSpy).toHaveBeenCalledTimes(2))

    window.dispatchEvent(new Event('fossilsafe:unauthorized'))
    expect(clearCsrfSpy).toHaveBeenCalledTimes(3)
    authView.unmount()

    vi.spyOn(api, 'getJobs').mockResolvedValue({ success: true, data: { jobs: [] } })
    vi.spyOn(api, 'getTapes').mockResolvedValue({
      success: true,
      data: {
        tapes: [
          { barcode: 'T001L6', status: 'in_use', location_type: 'drive', drive_id: '0' },
          { barcode: 'T002L6', status: 'in_use', location_type: 'drive', drive_id: '1' },
        ],
      },
    })
    vi.spyOn(api, 'getDriveHealth').mockResolvedValue({
      success: true,
      data: {
        drives: [
          { id: '0', type: 'LTO-6', status: 'writing', current_tape: 'T001L6', cleaning_needed: false },
          { id: '1', type: 'LTO-6', status: 'reading', current_tape: 'T002L6', cleaning_needed: false },
        ],
      },
    })

    wrap(<DashboardPage />)
    const unloadBtns = await screen.findAllByRole('button', { name: /Unload/i })
    const eraseBtns = await screen.findAllByRole('button', { name: /Erase/i })
    expect(unloadBtns).toHaveLength(2)
    expect(eraseBtns).toHaveLength(2)
    for (const btn of [...unloadBtns, ...eraseBtns]) {
      expect(btn).toBeDisabled()
    }
  })
})
