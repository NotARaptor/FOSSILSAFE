import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { ToastProvider } from '@/contexts/ToastContext'
import { DemoModeContext } from '@/lib/demoModeData'
import { AuthContext } from '@/contexts/authStore'
import AutopilotPanel from '@/components/settings/AutopilotPanel'
import ExternalMediaPanel from '@/components/equipment/ExternalMediaPanel'
import AccountSecurityPanel from '@/components/settings/AccountSecurityPanel'
import UsersTab from '@/components/settings/UsersTab'
import EquipmentPage from '@/pages/EquipmentPage'
import { api } from '@/lib/api'

function renderWithAuth(ui: React.ReactElement, role: 'admin' | 'operator' | 'viewer' = 'admin') {
  return render(
    <MemoryRouter>
      <AuthContext.Provider
        value={{
          user: { id: 1, username: 'tester', role, has_2fa: true },
          token: 'tok',
          isAuthenticated: true,
          requires2FA: false,
          isLoading: false,
          login: vi.fn(),
          logout: vi.fn(),
          verify2FA: vi.fn(),
          checkAuth: vi.fn(),
        }}
      >
        <DemoModeContext.Provider value={{ isDemoMode: false, toggleDemoMode: vi.fn(), mockStats: {} as never, mockDrives: [], mockTapes: [], mockJobs: [] }}>
          <ToastProvider>{ui}</ToastProvider>
        </DemoModeContext.Provider>
      </AuthContext.Provider>
    </MemoryRouter>
  )
}

describe('Operational panels and account security UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('AutopilotPanel renders status/alerts and gates settings save to admin', async () => {
    vi.spyOn(api, 'getAutopilotStatus').mockResolvedValue({ success: true, data: { status: { state: 'idle' } } })
    vi.spyOn(api, 'getAutopilotNextAction').mockResolvedValue({ success: true, data: { action: null } })
    vi.spyOn(api, 'getAutopilotSettings').mockResolvedValue({
      success: true,
      data: { settings: { auto_resolve_enabled: false, destructive_automation_enabled: false, max_retries: 3, retry_backoff_base: 5 } },
    })
    vi.spyOn(api, 'getAutopilotAlerts').mockResolvedValue({
      success: true,
      data: { alerts: [{ id: 'a1', level: 'warning', message: 'Check drive 0', acknowledged: false }] },
    })
    vi.spyOn(api, 'getAutopilotActions').mockResolvedValue({ success: true, data: { actions: [] } })

    renderWithAuth(<AutopilotPanel />, 'viewer')
    await waitFor(() => expect(screen.getByText('Check drive 0')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /Save Autopilot Settings/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Acknowledge/i })).not.toBeInTheDocument()
  })

  it('ExternalMediaPanel requires confirmation before mounting and hides actions for viewer', async () => {
    vi.spyOn(api, 'listExternalMedia').mockResolvedValue({
      success: true,
      data: {
        drives: [{ device: '/dev/sdb1', name: 'USB_DR', size: 1024, size_human: '1 KB', filesystem: 'ext4', is_mounted: false }],
      },
    })
    const mountSpy = vi.spyOn(api, 'mountExternalMedia').mockResolvedValue({ success: true, data: { mount_point: '/mnt/usb' } })

    const { unmount } = renderWithAuth(<ExternalMediaPanel />, 'viewer')
    await waitFor(() => expect(screen.getByText('USB_DR')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Mount' })).not.toBeInTheDocument()
    unmount()

    renderWithAuth(<ExternalMediaPanel />, 'operator')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Mount' })).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Mount' }))
    expect(mountSpy).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Mount Device' }))
    await waitFor(() => expect(mountSpy).toHaveBeenCalledWith('/dev/sdb1'))
  })

  it('EquipmentPage shows maintenance banner and requires typing RECOVER for library recovery', async () => {
    vi.spyOn(api, 'getDriveHealth').mockResolvedValue({ success: true, data: { drives: [] } })
    vi.spyOn(api, 'getSystemStats').mockResolvedValue({ success: true, data: { tapes_online: 0, total_slots: 0 } })
    vi.spyOn(api, 'getPredictiveDriveHealth').mockResolvedValue({ success: true, data: {} })
    vi.spyOn(api, 'getLibraryReconciliation').mockResolvedValue({ success: true, data: { reconciliation: {} } })
    vi.spyOn(api, 'getMaintenanceActive').mockResolvedValue({ success: true, data: { active: true } })
    vi.spyOn(api, 'listExternalMedia').mockResolvedValue({ success: true, data: { drives: [] } })
    const recoverSpy = vi.spyOn(api, 'recoverLibrary').mockResolvedValue({ success: true, data: { result: 'ok' } })

    renderWithAuth(<EquipmentPage />, 'admin')
    await waitFor(() => expect(screen.getByTestId('maintenance-active-banner')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: /Library Recovery/i }))
    const runBtn = screen.getByRole('button', { name: /Run Recovery/i })
    expect(runBtn).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/Type RECOVER to confirm/i), { target: { value: 'RECOVER' } })
    expect(runBtn).not.toBeDisabled()
    fireEvent.click(runBtn)
    await waitFor(() => expect(recoverSpy).toHaveBeenCalledWith(0))
  })

  it('AccountSecurityPanel renders change password and recovery codes status', async () => {
    vi.spyOn(api, 'getRecoveryCodesStatus').mockResolvedValue({ success: true, data: { remaining: 7 } })
    renderWithAuth(<AccountSecurityPanel />, 'operator')
    await waitFor(() => expect(screen.getByText('7')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: /Update Password/i })).toBeInTheDocument()
  })

  it('UsersTab shows scoped API keys section for admin and reveals key once', async () => {
    vi.spyOn(api, 'getUsers').mockResolvedValue({
      success: true,
      data: { users: [{ id: 1, username: 'tester', role: 'admin', is_active: true, has_2fa: true, created_at: '2026-12-30T00:00:00Z' }] },
    })
    vi.spyOn(api, 'listApiKeys').mockResolvedValue({ success: true, data: { api_keys: [] } })
    vi.spyOn(api, 'createApiKey').mockResolvedValue({
      success: true,
      data: {
        api_key: { id: 1, name: 'prom', key_prefix: 'abcd1234', role: 'viewer', created_at: '2026-12-30T15:00:00Z' },
        key: 'fsk_abcd1234_secretvalue',
      },
    })

    renderWithAuth(<UsersTab isDemoMode={false} openConfirm={vi.fn()} onOpenAddUser={vi.fn()} refreshKey={0} />, 'admin')
    await waitFor(() => expect(screen.getByTestId('api-keys-section')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /Create API Key/i }))
    fireEvent.change(screen.getByLabelText(/API key name/i), { target: { value: 'prom' } })
    fireEvent.click(screen.getByRole('button', { name: /^Create Key$/i }))
    await waitFor(() => expect(screen.getByText('fsk_abcd1234_secretvalue')).toBeInTheDocument())
  })
})
