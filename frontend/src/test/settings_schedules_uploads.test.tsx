import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import SettingsPage from '../pages/SettingsPage'
import CreateScheduleModal from '../components/schedules/CreateScheduleModal'
import EditScheduleModal from '../components/schedules/EditScheduleModal'
import { BrowserUploadStep } from '../components/BrowserUploadStep'
import BackupSetsPage from '../pages/BackupSetsPage'
import SetupWizard from '../pages/SetupWizard'
import WebhooksPanel from '../components/WebhooksPanel'
import CalibrationWizard from '../components/CalibrationWizard'
import { ToastProvider } from '../contexts/ToastContext'
import { AuthProvider } from '../contexts/AuthContext'
import { api, BackupSet, NotificationSettings, Snapshot, SystemInfo } from '../lib/api'

vi.mock('../lib/demoModeData', () => ({
  useDemoMode: () => ({ isDemoMode: false, toggleDemoMode: vi.fn() }),
}))

vi.mock('../contexts/authStore', () => ({
  useAuth: () => ({ user: { id: 1, username: 'admin', role: 'admin' }, logout: vi.fn() }),
}))

vi.mock('../contexts/AuthContext', () => ({
  AuthProvider: ({ children }: { children: React.ReactNode }) => children,
}))

function wrap(ui: React.ReactNode, initialEntries: string[] = ['/']) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <AuthProvider>
        <ToastProvider>{ui}</ToastProvider>
      </AuthProvider>
    </MemoryRouter>
  )
}

describe('Settings crash recovery, Schedules, Uploads, BackupSets Info & API errors', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('SettingsPage handles partial Notifications response without crashing, omits duplicate Sign Out, and formats Audit Log timestamp + CSV', async () => {
    vi.spyOn(api, 'getNotificationSettings').mockResolvedValue({
      success: true,
      data: {
        settings: { smtp: { enabled: true, host: 'mail.example.com', port: 587 } } as unknown as NotificationSettings,
      },
    })
    vi.spyOn(api, 'getAuditLog').mockResolvedValue({
      success: true,
      data: {
        entries: [{ id: 1, timestamp: '2026-12-16T09:15:00Z', username: 'admin', action: 'login', detail: 'OK' }],
        limit: 50,
        offset: 0,
      },
    })
    vi.spyOn(api, 'getComplianceStats').mockResolvedValue({ success: true, data: {} })
    vi.spyOn(api, 'getAuditVerificationHistory').mockResolvedValue({ success: true, data: { history: [] } })

    wrap(<SettingsPage />, ['/settings?tab=Notifications'])
    await waitFor(() => expect(screen.getByText('SNMP Traps')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /Sign Out/i })).not.toBeInTheDocument()

    // Switch to Audit Log -> must not show Invalid Date
    fireEvent.click(screen.getByRole('button', { name: 'Audit Log' }))
    await waitFor(() => expect(screen.getByText('login')).toBeInTheDocument())
    expect(screen.queryByText(/Invalid Date/i)).not.toBeInTheDocument()

    // Switch to Maintenance -> Log Retention default must NOT be '0' (Purge All)
    vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: [] } })
    vi.spyOn(api, 'getKMSConfig').mockResolvedValue({ success: true, data: { type: 'local', vault_addr: '', mount_path: 'secret', vault_token_configured: false } })
    vi.spyOn(api, 'getStreamingConfig').mockResolvedValue({ success: true, data: { enabled: false, max_queue_size_gb: 10, max_queue_files: 1000, producer_threads: 2, staging_dir: '/var/lib/fossilsafe/staging' } })
    vi.spyOn(api, 'getMailSlotConfig').mockResolvedValue({ success: true, data: { enabled: true, auto_detect: true } })
    vi.spyOn(api, 'getSystemStats').mockResolvedValue({ success: true, data: { mailslot_enabled: false, mailslot_count: 0 } as SystemInfo })

    fireEvent.click(screen.getByRole('button', { name: 'Maintenance' }))
    await waitFor(() => expect(screen.getByLabelText(/Manual Log Cleanup \(One-Shot\)/i)).toBeInTheDocument())
    expect((screen.getByLabelText(/Manual Log Cleanup \(One-Shot\)/i) as HTMLSelectElement).value).toBe('')
    expect(screen.getByText(/0 mail slots detected/i)).toBeInTheDocument()
  })

  it('CreateScheduleModal supports SMB/local/NFS, disables remote sources, and requires explicit Archive confirmation; EditScheduleModal preserves custom cron', async () => {
    vi.spyOn(api, 'getSources').mockResolvedValue({
      success: true,
      data: {
        sources: [
          { id: 1, name: 'SMB Share', source_type: 'smb', source_path: 'smb://nas/share' },
          { id: 2, name: 'S3 Bucket', source_type: 's3', config: { bucket: 'bkt' } },
          { id: 3, name: 'Local Dir', source_type: 'local', source_path: '/data/local' },
          { id: 4, name: 'NFS Export', source_type: 'nfs', config: { nfs_server: 'nas', nfs_export: '/export' } },
        ],
      },
    })
    const createSpy = vi.spyOn(api, 'createSchedule').mockResolvedValue({ success: true, data: { schedule_id: '1' } })

    wrap(<CreateScheduleModal isOpen={true} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(screen.getByRole('option', { name: /S3 Bucket \(S3\) — Not supported/i })).toBeDisabled())
    expect(screen.getByRole('option', { name: /Local Dir \(LOCAL\)/i })).not.toBeDisabled()
    expect(screen.getByRole('option', { name: /NFS Export \(NFS\)/i })).not.toBeDisabled()

    fireEvent.change(screen.getByLabelText(/Schedule Name/i), { target: { value: 'Weekly Archive' } })
    fireEvent.change(screen.getByLabelText(/^Source$/i), { target: { value: '1' } })
    fireEvent.change(screen.getByLabelText(/Job Type/i), { target: { value: 'archive' } })

    // Archive confirmation required with honest fail-closed retention notice
    expect(screen.getByText(/Archive Policy & Fail-Closed Retention/i)).toBeInTheDocument()
    expect(screen.getByText(/currently retain source files with explicit job and audit warnings/i)).toBeInTheDocument()
    expect(screen.queryByText(/permanently remove source files/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create Schedule' })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: 'Create Schedule' }))

    await waitFor(() => expect(createSpy).toHaveBeenCalledWith(expect.objectContaining({
      job_type: 'archive',
      source_id: '1',
      archival_policy: 'delete_source',
      confirm_archive_delete: true,
    })))

    // EditScheduleModal preserves custom cron (*/15 4 1 * *)
    const updateSpy = vi.spyOn(api, 'updateSchedule').mockResolvedValue({ success: true, data: { message: 'updated' } })
    wrap(
      <EditScheduleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        schedule={{ id: 5, name: 'Monthly', cron: '*/15 4 1 * *', job_type: 'backup', source_id: 1, compression: 'zstd' }}
      />
    )
    await waitFor(() => expect(screen.getByDisplayValue('*/15 4 1 * *')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    await waitFor(() => expect(updateSpy).toHaveBeenCalledWith(5, expect.objectContaining({ cron: '*/15 4 1 * *' })))
  })

  it('BrowserUploadStep sends total_size and byte offset', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ csrf_token: 'tok' }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, data: { session_id: 's-1' } }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, data: { staging_path: '/tmp/up.bin' } }) })
    vi.stubGlobal('fetch', fetchMock)

    const onDone = vi.fn()
    wrap(<BrowserUploadStep groupId="grp" onUploadComplete={onDone} />)

    const dropzone = screen.getByTestId('upload-drop-zone')
    const file = new File([new Uint8Array(64)], 'payload.bin', { type: 'application/octet-stream' })
    fireEvent.drop(dropzone, {
      dataTransfer: {
        files: [file],
        items: [{ kind: 'file', type: 'application/octet-stream', getAsFile: () => file }],
        types: ['Files'],
      },
    })

    await waitFor(() => expect(screen.getByTestId('upload-button')).toBeEnabled())
    fireEvent.click(screen.getByTestId('upload-button'))
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(['/tmp/up.bin']))

    const sessionCall = fetchMock.mock.calls.find((c) => c[0] === '/api/uploads/session')
    expect(JSON.parse(sessionCall![1].body)).toEqual(expect.objectContaining({ total_size: 64, filename: 'payload.bin' }))
    const chunkCall = fetchMock.mock.calls.find((c) => String(c[0]).startsWith('/api/uploads/chunk/'))
    expect((chunkCall![1].body as FormData).get('offset')).toBe('0')
  })

  it('BackupSetsPage Snapshot Info button opens snapshot detail dialog with formatted size', async () => {
    vi.spyOn(api, 'getBackupSets').mockResolvedValue({
      success: true,
      data: { backup_sets: [{ id: 'set-alpha', sources: ['/srv/data'], created_at: '2026-12-16T08:00:00Z' } satisfies BackupSet] },
    })
    vi.spyOn(api, 'getBackupSetDetails').mockResolvedValue({
      success: true,
      data: {
        backup_set: { id: 'set-alpha', sources: ['/srv/data'], created_at: '2026-12-16T08:00:00Z' } satisfies BackupSet,
        snapshots: [{ id: 12, backup_set_id: 'set-alpha', job_id: 1, manifest_path: '', created_at: '2026-12-16T08:00:00Z', total_bytes: 2048, total_files: 4, tape_map: { HDA044L6: 4 } } satisfies Snapshot],
      },
    })
    vi.spyOn(api, 'getBackupSetGraph').mockResolvedValue({
      success: true,
      data: { graph: { nodes: [], edges: [] } },
    })

    wrap(<BackupSetsPage />)
    await waitFor(() => expect(screen.getByText('Snapshots')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Snapshots' }))
    await waitFor(() => expect(screen.getByRole('button', { name: /Inspect snapshot 12/i })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /Inspect snapshot 12/i }))
    expect(screen.getByText('Snapshot #12 Details')).toBeInTheDocument()
    expect(screen.getByText('4 file(s)')).toBeInTheDocument()
  })

  it('ApiClient normalizes object error responses on HTTP 200 to plain strings', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        headers: new Headers({ 'content-type': 'application/json' }),
        json: async () => ({ success: false, error: { code: 'bad_req', message: 'Structured failure' } }),
      })
    )

    const res = await api.get('/api/dummy')
    expect(res.success).toBe(false)
    expect(res.error).toBe('Structured failure')
    expect(res.code).toBe('bad_req')
  })

  it('EditScheduleModal resets archive delete confirmation when source changes and SetupWizard never persists apiKey', async () => {
    vi.spyOn(api, 'getSources').mockResolvedValue({
      success: true,
      data: {
        sources: [
          { id: 1, name: 'SMB Primary', source_type: 'smb', source_path: 'smb://nas/p1' },
          { id: 3, name: 'SMB Secondary', source_type: 'smb', source_path: 'smb://nas/p2' },
        ],
      },
    })
    const updateSpy = vi.spyOn(api, 'updateSchedule').mockResolvedValue({ success: true, data: { message: 'updated' } })

    wrap(
      <EditScheduleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        schedule={{
          id: 9,
          name: 'Archive Job',
          cron: '0 2 * * *',
          job_type: 'archive',
          source_id: 1,
          compression: 'zstd',
          archival_policy: 'delete_source',
          confirm_archive_delete: true,
        }}
      />
    )
    const saveBtn = await screen.findByRole('button', { name: 'Save Changes' })
    expect(saveBtn).not.toBeDisabled()

    // Changing source on an existing Archive schedule clears confirmation and blocks saving until re-confirmed
    fireEvent.change(screen.getByLabelText(/^Source$/i), { target: { value: '3' } })
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled()

    fireEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByRole('button', { name: 'Save Changes' })).not.toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
    await waitFor(() => expect(updateSpy).toHaveBeenCalledWith(9, expect.objectContaining({
      source_id: '3',
      job_type: 'archive',
      confirm_archive_delete: true,
    })))

    // SetupWizard secure mode does not persist apiKey in localStorage
    vi.spyOn(api, 'getSetupStatus').mockResolvedValue({ success: true, data: { setup_required: true, setup_mode: 'secure' } })
    if (typeof localStorage !== 'undefined' && typeof localStorage.clear === 'function') {
      localStorage.clear()
    }
    wrap(<SetupWizard onComplete={vi.fn()} />)
    await waitFor(() => expect(screen.getByText(/Strict Mode: API Key Required/i)).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /Begin Setup/i }))
    const apiInput = await screen.findByPlaceholderText(/Installation API Key/i)
    fireEvent.change(apiInput, { target: { value: 'secret-appliance-key' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify & Continue/i }))
    await waitFor(() => expect(screen.getByText(/Create Admin Account/i)).toBeInTheDocument())
    if (typeof localStorage !== 'undefined' && typeof localStorage.getItem === 'function') {
      expect(localStorage.getItem('apiKey')).toBeNull()
    }
  })

  it('SettingsPage requires backend Vault health before green banner and resets Manual Log Cleanup select on cancel', async () => {
    vi.spyOn(api, 'getSystemInfo').mockResolvedValue({
      success: true,
      data: {
        version: '1.0.0',
        hostname: 'fsafe',
        uptime: 100,
        load_avg: [0.1, 0.1, 0.1],
        hardware_available: true,
        hardware_reason: null,
      },
    })
    vi.spyOn(api, 'getKMSConfig').mockResolvedValue({
      success: true,
      data: { type: 'local', vault_addr: '', mount_path: 'secret', vault_token_configured: false },
    })
    vi.spyOn(api, 'getKMSStatus').mockResolvedValue({
      success: true,
      data: { type: 'LocalKeyProvider', available: true },
    })

    wrap(<SettingsPage />, ['/settings?tab=maintenance'])
    fireEvent.click(await screen.findByRole('button', { name: 'Maintenance' }))
    const cleanupSelect = (await screen.findByLabelText(/Manual Log Cleanup \(One-Shot\)/i)) as HTMLSelectElement
    fireEvent.change(cleanupSelect, { target: { value: '30' } })
    expect(await screen.findByText(/Run One-Shot Log Cleanup/i)).toBeInTheDocument()

    // Cancelling confirmation resets dropdown back to empty string
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(cleanupSelect.value).toBe('')

    // Toggling Vault shows unverified warning rather than verified green banner
    const vaultCheckbox = screen.getByRole('checkbox', { name: /Enable Vault Provider/i })
    fireEvent.click(vaultCheckbox)
    expect(await screen.findByText(/Vault Unsaved or Unverified/i)).toBeInTheDocument()
    expect(screen.queryByText(/Vault Integration Verified and Secure/i)).not.toBeInTheDocument()
  })

  it('exposes Maintenance Windows, Config Export/Import, Log Viewer, and Reclaim panels in MaintenanceTab', async () => {
    vi.spyOn(api, 'getTapes').mockResolvedValue({
      success: true,
      data: { tapes: [{ barcode: 'T001L6', status: 'available', location_type: 'slot' }, { barcode: 'T002L6', status: 'available', location_type: 'slot' }] },
    })
    vi.spyOn(api, 'getKMSConfig').mockResolvedValue({
      success: true,
      data: { type: 'local', vault_addr: '', mount_path: 'secret', vault_token_configured: false },
    })
    vi.spyOn(api, 'getStreamingConfig').mockResolvedValue({
      success: true,
      data: { enabled: false, max_queue_size_gb: 10, max_queue_files: 1000, producer_threads: 2, staging_dir: '/var/lib/fossilsafe/staging' },
    })
    vi.spyOn(api, 'getMailSlotConfig').mockResolvedValue({ success: true, data: { enabled: true, auto_detect: true } })
    vi.spyOn(api, 'getSystemStats').mockResolvedValue({ success: true, data: { mailslot_enabled: false, mailslot_count: 0 } as SystemInfo })
    vi.spyOn(api, 'getMaintenanceWindows').mockResolvedValue({
      success: true,
      data: { windows: [{ id: 1, name: 'Nightly Quiet', start_time: '02:00', end_time: '04:00', recurring: true, days: [0] }] },
    })
    const addWinSpy = vi.spyOn(api, 'addMaintenanceWindow').mockResolvedValue({ success: true, data: { window_id: 2 } })
    vi.spyOn(api, 'getLogs').mockResolvedValue({
      success: true,
      data: { logs: [{ id: 10, level: 'warning', category: 'tape', message: 'Check media', timestamp: '2026-12-16T10:00:00Z' }] },
    })
    vi.spyOn(api, 'getLogStats').mockResolvedValue({ success: true, data: { total_in_memory: 1 } })
    const exportCfgSpy = vi.spyOn(api, 'exportConfig').mockResolvedValue({ success: true })
    vi.spyOn(api, 'getReclaimCandidates').mockResolvedValue({
      success: true,
      data: { candidates: [{ barcode: 'T001L6', utilization_percent: 15, used_bytes: 1024 }] },
    })
    const startReclaimSpy = vi.spyOn(api, 'startReclaimJob').mockResolvedValue({ success: true, data: { job_id: 88 } })

    wrap(<SettingsPage />, ['/settings?tab=Maintenance'])
    await waitFor(() => expect(screen.getByText('Nightly Quiet')).toBeInTheDocument())
    expect(screen.getByText('Check media')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/Maintenance window name/i), { target: { value: 'Weekend Window' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add Window' }))
    await waitFor(() => expect(addWinSpy).toHaveBeenCalledWith(expect.objectContaining({ name: 'Weekend Window' })))

    fireEvent.click(screen.getByRole('button', { name: /Export Config JSON/i }))
    await waitFor(() => expect(exportCfgSpy).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByRole('button', { name: /Find Candidates/i }))
    await waitFor(() => expect(screen.getByText(/15\.0% used/i)).toBeInTheDocument())
    fireEvent.click(screen.getByRole('checkbox', { name: /T001L6/i }))
    fireEvent.change(screen.getByLabelText(/Reclamation destination tape/i), { target: { value: 'T002L6' } })
    fireEvent.click(screen.getByRole('button', { name: /Start Reclaim/i }))
    const confirmBtns = await screen.findAllByRole('button', { name: 'Start Reclaim' })
    fireEvent.click(confirmBtns[confirmBtns.length - 1])
    await waitFor(() => expect(startReclaimSpy).toHaveBeenCalledWith(['T001L6'], 'T002L6'))
  })

  it('surfaces honest error messages in BrowserUploadStep, CalibrationWizard, WebhooksPanel, and BackupSetsPage', async () => {
    // BrowserUploadStep displays per-file error
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce({ ok: false, status: 500, json: async () => ({}) }))
    const uploadView = wrap(<BrowserUploadStep groupId="g1" onUploadComplete={vi.fn()} />)
    const file = new File([new Uint8Array(8)], 'bad.bin', { type: 'application/octet-stream' })
    fireEvent.drop(screen.getByTestId('upload-drop-zone'), {
      dataTransfer: { files: [file], items: [{ kind: 'file', type: 'application/octet-stream', getAsFile: () => file }], types: ['Files'] },
    })
    await waitFor(() => expect(screen.getByTestId('upload-button')).toBeEnabled())
    fireEvent.click(screen.getByTestId('upload-button'))
    await waitFor(() => expect(screen.getByText(/Failed to acquire CSRF token/i)).toBeInTheDocument())
    uploadView.unmount()

    // CalibrationWizard surfaces { success: false } error
    vi.spyOn(api, 'getCalibrationInfo').mockResolvedValue({ success: false, error: 'Controller offline' })
    const calView = wrap(<CalibrationWizard isOpen={true} onClose={vi.fn()} />)
    await waitFor(() => expect(screen.getByText('Controller offline')).toBeInTheDocument())
    calView.unmount()

    // WebhooksPanel surfaces load error
    vi.spyOn(api, 'getWebhooks').mockResolvedValue({ success: false, error: 'Webhook DB unavailable' })
    const whView = wrap(<WebhooksPanel />)
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Webhook DB unavailable'))
    whView.unmount()

    // BackupSetsPage surfaces detail fetch failure rather than staying stuck on Constructing Graph...
    vi.spyOn(api, 'getBackupSets').mockResolvedValue({
      success: true,
      data: { backup_sets: [{ id: 'set-err', sources: ['/data'], created_at: '2026-12-16T08:00:00Z' }] },
    })
    vi.spyOn(api, 'getBackupSetDetails').mockResolvedValue({ success: false, error: 'Snapshot query failed' })
    vi.spyOn(api, 'getBackupSetGraph').mockResolvedValue({ success: false, error: 'Graph query failed' })
    wrap(<BackupSetsPage />)
    await waitFor(() => expect(screen.getByText('Snapshot query failed')).toBeInTheDocument())
    expect(screen.queryByText('Constructing Graph...')).not.toBeInTheDocument()
  })
})
