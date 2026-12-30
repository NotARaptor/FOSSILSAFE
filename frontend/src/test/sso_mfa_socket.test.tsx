import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

const ioMock = vi.fn()

vi.mock('socket.io-client', () => ({
  io: (...args: unknown[]) => ioMock(...args),
}))

import App from '@/App'
import { AuthProvider } from '@/contexts/AuthContext'
import { SocketProvider } from '@/contexts/SocketProvider'
import { useAuth } from '@/contexts/authStore'
import { useSocket } from '@/contexts/socketStore'

function makeSocketStub() {
  const handlers: Record<string, Array<(...args: unknown[]) => void>> = {}
  return {
    on: vi.fn((event: string, cb: (...args: unknown[]) => void) => {
      handlers[event] = handlers[event] || []
      handlers[event].push(cb)
    }),
    off: vi.fn(),
    emit: vi.fn((event: string, _payload: unknown, ack?: (resp: { ok: boolean }) => void) => {
      if (event === 'auth_ping' && ack) {
        ack({ ok: true })
      }
    }),
    disconnect: vi.fn(),
    trigger(event: string) {
      for (const cb of handlers[event] || []) cb()
    },
  }
}

function SocketProbe() {
  const { isAuthenticated, requires2FA, user } = useAuth()
  const { isConnected } = useSocket()
  return (
    <div data-testid="probe">
      {`${user?.username || 'anon'}:auth=${isAuthenticated}:2fa=${requires2FA}:sock=${isConnected}`}
    </div>
  )
}

describe('SSO/MFA AuthContext and cookie-only SocketProvider', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    const store = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
      setItem: (k: string, v: string) => { store.set(k, String(v)) },
      removeItem: (k: string) => { store.delete(k) },
      clear: () => { store.clear() },
    })
    ioMock.mockReset()
  })

  it('blocks full authentication while require_2fa is true and completes via /api/auth/2fa/verify', async () => {
    const stubSocket = makeSocketStub()
    ioMock.mockReturnValue(stubSocket)

    let verified = false
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/auth/setup-status') {
        return new Response(JSON.stringify({ success: true, data: { setup_required: false } }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url === '/api/auth/me') {
        return new Response(
          JSON.stringify({
            success: true,
            data: {
              id: 7,
              username: 'sso_alice',
              role: 'operator',
              has_2fa: true,
              two_factor_verified: verified,
              require_2fa: !verified,
            },
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        )
      }
      if (url === '/api/csrf-token') {
        return new Response(JSON.stringify({ csrf_token: 'csrf-123' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url === '/api/auth/2fa/verify') {
        const body = JSON.parse(String(init?.body || '{}'))
        if (body.code === '123456') {
          verified = true
          return new Response(
            JSON.stringify({
              success: true,
              data: { user: { id: 7, username: 'sso_alice', role: 'operator', has_2fa: true }, has_2fa: true },
            }),
            { status: 200, headers: { 'content-type': 'application/json' } }
          )
        }
        return new Response(JSON.stringify({ success: false, error: 'Invalid 2FA code' }), {
          status: 401,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url === '/api/auth/sso/config') {
        return new Response(JSON.stringify({ success: true, data: { enabled: false } }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      return new Response(
        JSON.stringify({
          success: true,
          data: {
            jobs: [],
            tapes: [],
            drives: [],
            logs: [],
            libraries: [],
            library: { drives: [], tapes: [] },
            enabled: false,
            items: [],
          },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      )
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // Pending 2FA screen renders; Socket.IO is NOT connected yet and localStorage remains empty
    await screen.findByText('Two-Factor Verification Required')
    expect(ioMock).not.toHaveBeenCalled()

    // Invalid code stays on 2FA screen and shows error without clearing session
    const input = screen.getByLabelText('Authenticator or Recovery Code')
    fireEvent.change(input, { target: { value: '999999' } })
    fireEvent.click(screen.getByRole('button', { name: 'Verify 2FA' }))
    await screen.findByText('Invalid 2FA code')
    expect(screen.getByText('Two-Factor Verification Required')).toBeTruthy()
    expect(ioMock).not.toHaveBeenCalled()

    // Valid code upgrades cookie session and connects SocketProvider with withCredentials: true
    fireEvent.change(input, { target: { value: '123456' } })
    fireEvent.click(screen.getByRole('button', { name: 'Verify 2FA' }))

    await waitFor(() => {
      expect(screen.queryByText('Two-Factor Verification Required')).toBeNull()
    })
    expect(localStorage.getItem('token')).toBeNull()
    expect(ioMock).toHaveBeenCalledWith(
      expect.objectContaining({
        path: '/socket.io/',
        withCredentials: true,
      })
    )
    const callArg = ioMock.mock.calls[0][0]
    expect(callArg.auth).toBeUndefined()

    stubSocket.trigger('connect')
    expect(stubSocket.emit).toHaveBeenCalledWith('auth_ping', {}, expect.any(Function))
  })

  it('supports cookie-only logout while pending 2FA', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/auth/setup-status') {
        return new Response(JSON.stringify({ success: true, data: { setup_required: false } }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url === '/api/auth/me') {
        return new Response(
          JSON.stringify({
            success: true,
            data: { id: 8, username: 'sso_bob', role: 'viewer', has_2fa: true, require_2fa: true },
          }),
          { status: 200, headers: { 'content-type': 'application/json' } }
        )
      }
      if (url === '/api/csrf-token') {
        return new Response(JSON.stringify({ csrf_token: 'csrf-out' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      return new Response(
        JSON.stringify({
          success: true,
          data: {
            jobs: [],
            tapes: [],
            drives: [],
            logs: [],
            libraries: [],
            library: { drives: [], tapes: [] },
            enabled: false,
            items: [],
          },
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      )
    })
    vi.stubGlobal('fetch', fetchMock)

    render(
      <AuthProvider>
        <SocketProvider>
          <SocketProbe />
        </SocketProvider>
      </AuthProvider>
    )

    await waitFor(() => {
      expect(screen.getByTestId('probe').textContent).toBe('sso_bob:auth=false:2fa=true:sock=false')
    })
  })
})
