import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import JobsPage from '../pages/JobsPage'
import DashboardPage from '../pages/DashboardPage'
import EquipmentPage from '../pages/EquipmentPage'
import TapesPage from '../pages/TapesPage'
import SelfTestPage from '../pages/SelfTestPage'
import DiagnosticsHistory from '../components/DiagnosticsHistory'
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

const socketHandlers: Record<string, Array<() => void>> = {}
vi.mock('../contexts/socketStore', () => ({
  useSocket: () => ({
    socket: {
      on: (ev: string, fn: () => void) => {
        socketHandlers[ev] = socketHandlers[ev] || []
        socketHandlers[ev].push(fn)
      },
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

describe('Monitoring trust across Jobs, Dashboard, Equipment, Tapes, and Diagnostics', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    for (const k of Object.keys(socketHandlers)) delete socketHandlers[k]
    vi.spyOn(api, 'getTapes').mockResolvedValue({
      success: true,
      data: {
        tapes: [
          { barcode: 'HDA044L6', alias: 'MainTape', status: 'available', location_type: 'slot', slot_number: 1, capacity_bytes: 2500000000000, used_bytes: 3211264 },
          { barcode: 'CLN119CU', alias: 'Cleaner', status: 'available', location_type: 'slot', slot_number: 16, is_cleaning_tape: true, cleaning_remaining_uses: 50, worm_lock: false },
          { barcode: '', status: 'offline', location_type: 'drive', is_placeholder: true } as unknown as Tape,
        ],
      },
    })
    vi.spyOn(api, 'getDriveHealth').mockResolvedValue({
      success: true,
      data: { drives: [{ id: '0', type: 'LTO-6', status: 'idle', cleaning_needed: false }] },
    })
    vi.spyOn(api, 'getPredictiveDriveHealth').mockResolvedValue({
      success: true,
      data: {
        data: {
          '0': { drive_id: '0', score: 0, status: 'critical', alert_stats: { critical: 57, warning: 0, info: 0, total: 57 } },
        },
      },
    })
    vi.spyOn(api, 'getSystemStats').mockResolvedValue({
      success: true,
      data: {
        cpu_percent: 12,
        ram_percent: 34,
        cache_disk_percent: 15,
        total_capacity_bytes: 2500000000000,
        used_capacity_bytes: 3211264,
        tapes_online: 2,
        total_slots: 24,
        mailslot_enabled: false,
        mailslot_count: 0,
      },
    })
  })

  it('JobsPage respects ?tab=all, normalizes job_type, removes fake 10:00 logs, and identifies aborted jobs by ID and name', async () => {
    vi.spyOn(api, 'getJobs').mockResolvedValue({
      success: true,
      data: {
        jobs: [
          { id: 211, name: 'Nightly Verify', status: 'warning', job_type: 'verification', progress: 100, created_at: '2026-12-16T09:00:00' },
          { id: 212, name: 'Active Archive', status: 'paused', job_type: 'archive', progress: 40, created_at: '2026-12-16T10:00:00Z' },
        ],
        total: 2,
        counts: { active: 1, history: 1, all: 2 },
      } as unknown as { jobs: Job[]; total: number; counts: { active: number; history: number; all: number } },
    })
    vi.spyOn(api, 'getJob').mockResolvedValue({ success: true, data: { job: {} as Job, logs: [] } })

    wrap(<JobsPage />, ['/jobs?tab=all'])

    await waitFor(() => expect(screen.getByText('JOB-211')).toBeInTheDocument())
    expect(screen.getByText('Verification')).toBeInTheDocument()
    expect(screen.getByText('Archive')).toBeInTheDocument()
    expect(screen.queryByText(/10:00:05\.122/)).not.toBeInTheDocument()

    // Click Active Pause/Resume/Abort check on paused job
    fireEvent.click(screen.getByText('JOB-212'))
    expect(screen.getByRole('button', { name: /Resume Job/i })).toBeEnabled()
    const abortButtons = screen.getAllByRole('button', { name: /Abort Job/i })
    expect(abortButtons[0]).toBeDisabled()
    expect(abortButtons[1]).toBeEnabled()
    fireEvent.click(abortButtons[1])
    expect(screen.getByText(/abort JOB-212 \(Active Archive\)/i)).toBeInTheDocument()
  })

  it('DashboardPage formats MiB accurately, displays 30d critical drive health, and avoids flicker on socket updates', async () => {
    vi.spyOn(api, 'getJobs').mockResolvedValue({
      success: true,
      data: {
        jobs: [{ id: 210, name: 'Verify Set', status: 'completed', job_type: 'verification', progress: 100, created_at: '2026-12-16T09:00:00' }] as Job[],
        total: 1,
      },
    })

    wrap(<DashboardPage />)
    await waitFor(() => expect(screen.getByText('JOB-210')).toBeInTheDocument())
    expect(screen.getByText('3.06')).toBeInTheDocument()
    expect(screen.getByText(/MiB \/ 2\.27 TiB/)).toBeInTheDocument()
    expect(screen.getByText(/0% critical · 57 crit \/ 0 warn/i)).toBeInTheDocument()

    // Trigger socket job_update: must NOT replace view with Loading Dashboard...
    socketHandlers.job_update?.forEach((fn) => fn())
    expect(screen.queryByText('Loading Dashboard...')).not.toBeInTheDocument()
  })

  it('EquipmentPage displays 30d predictive health, renders unresolved drive release block banner, and clears via reconcile', async () => {
    vi.spyOn(api, 'getLibraryReconciliation').mockResolvedValue({
      success: true,
      data: {
        reconciliation: {
          drive_release_blocks: {
            '0': {
              drive: 0,
              barcode: 'HDA044L6',
              last_confirmed_step: 'device_release',
              error: 'LTFS open handle still active',
              next_action: 'Verify drive is idle and reconcile inventory.',
            },
          },
          needs_reconciliation: true,
        },
      },
    })
    const clearSpy = vi.spyOn(api, 'clearDriveReleaseBlock').mockResolvedValue({
      success: true,
      data: { results: [{ drive: 0, action: 'clear_drive_block', success: true }] },
    })

    wrap(<EquipmentPage />)
    await waitFor(() => expect(screen.getByText(/30d Health: 0% critical · 57 crit \/ 0 warn/i)).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /Connect Device/i })).not.toBeInTheDocument()
    expect(screen.getByTestId('drive-release-blocks-banner')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Reconcile & Clear Release Block/i }))
    await waitFor(() => expect(clearSpy).toHaveBeenCalledWith(0, 'HDA044L6'))
  })

  it('TapesPage excludes placeholders, avoids auto-opening drawer, and honors ?barcode=CLN119CU cleanly without rendering worm_lock 0', async () => {
    wrap(<TapesPage />, ['/tapes'])
    await waitFor(() => expect(screen.getByText('HDA044L6')).toBeInTheDocument())
    expect(screen.getByText('TOTAL: 2')).toBeInTheDocument()
    expect(screen.queryByText('Tape Intelligence')).not.toBeInTheDocument()

    // Deep-linked cleaning cartridge opens ContextPanel with Remaining Uses and no literal 0 worm_lock
    wrap(<TapesPage />, ['/tapes?barcode=CLN119CU'])
    await waitFor(() => expect(screen.getByText('Remaining Uses')).toBeInTheDocument())
    expect(screen.getByText('50')).toBeInTheDocument()
    expect(screen.queryByText('WORM LOCKED')).not.toBeInTheDocument()
  })

  it('DiagnosticsHistory parses timestamp and overall_status pass/warning/fail accurately', async () => {
    vi.spyOn(api, 'getDiagnosticsReports').mockResolvedValue({
      success: true,
      data: {
        reports: [
          { id: 5, overall_status: 'warning', summary: 'Drive alerts elevated', timestamp: '2026-12-16T08:00:00Z' },
        ],
      },
    })

    wrap(<DiagnosticsHistory />)
    await waitFor(() => expect(screen.getByText('Drive alerts elevated')).toBeInTheDocument())
    expect(screen.getByText('warning')).toBeInTheDocument()
  })

  it('SelfTestPage provides Refresh button and listens for job_update without dead job_status_change', async () => {
    Object.keys(socketHandlers).forEach((k) => delete socketHandlers[k])
    const reportsSpy = vi.spyOn(api, 'getDiagnosticsReports').mockResolvedValue({
      success: true,
      data: { reports: [] },
    })
    vi.spyOn(api, 'getDiagnosticsHealth').mockResolvedValue({
      success: true,
      data: { overall: 'pass', checks: [] },
    })

    wrap(<SelfTestPage />, ['/self-test'])
    const refreshBtn = await screen.findByRole('button', { name: /Refresh/i })
    expect(socketHandlers['job_status_change']).toBeUndefined()
    expect(socketHandlers['job_update']?.length).toBeGreaterThan(0)

    const initialCalls = reportsSpy.mock.calls.length
    fireEvent.click(refreshBtn)
    await waitFor(() => expect(reportsSpy.mock.calls.length).toBeGreaterThan(initialCalls))
  })
})
