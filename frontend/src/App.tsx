import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import React, { useState, useEffect, ReactNode } from "react"
import AppLayout from "@/layouts/AppLayout"
import DashboardPage from "@/pages/DashboardPage"
import TapesPage from "@/pages/TapesPage"
import JobsPage from "@/pages/JobsPage"
import RestorePage from "@/pages/RestorePage"
import EquipmentPage from "@/pages/EquipmentPage"
import SettingsPage from "@/pages/SettingsPage"
import RecoveryPage from "@/pages/RecoveryPage"
import SchedulesPage from "@/pages/SchedulesPage"
import SelfTestPage from "@/pages/SelfTestPage"
import BackupSetsPage from "@/pages/BackupSetsPage"
import SetupWizard from "@/pages/SetupWizard"
import LoginPage from "@/pages/LoginPage"
import { AuthProvider } from "@/contexts/AuthContext"
import { useAuth } from "@/contexts/authStore"
import { DemoModeProvider } from "@/lib/demoMode"
import { ToastProvider } from "@/contexts/ToastContext"

const queryClient = new QueryClient()

type AppState = 'loading' | 'error' | 'setup' | 'login' | 'authenticated'

function AppContent() {
  const { isAuthenticated, isLoading, login, checkAuth } = useAuth()
  const [appState, setAppState] = useState<AppState>('loading')
  const [setupRequired, setSetupRequired] = useState<boolean | null>(null)
  const [bootError, setBootError] = useState<string | null>(null)
  const [bootAttempt, setBootAttempt] = useState(0)

  useEffect(() => {
    let cancelled = false
    let retryCount = 0;
    const maxRetries = 5;
    setBootError(null)

    const checkSetupStatus = async () => {
      try {
        const res = await fetch('/api/auth/setup-status')
        if (!res.ok) throw new Error(`Backend responded with HTTP ${res.status}`)
        const data = await res.json()
        if (!cancelled) {
          setSetupRequired(data.data?.setup_required ?? false)
        }
      } catch (err) {
        console.error('Setup status check failed:', err)
        if (!cancelled && retryCount < maxRetries) {
          retryCount++;
          setTimeout(checkSetupStatus, 2000);
        } else if (!cancelled) {
          setSetupRequired(null)
          setBootError(err instanceof Error ? err.message : 'Unable to reach FossilSafe backend')
        }
      }
    }
    checkSetupStatus()
    return () => { cancelled = true }
  }, [bootAttempt])

  useEffect(() => {
    if (bootError) {
      setAppState('error')
    } else if (setupRequired === null || isLoading) {
      setAppState('loading')
    } else if (setupRequired) {
      setAppState('setup')
    } else if (!isAuthenticated) {
      setAppState('login')
    } else {
      setAppState('authenticated')
    }
  }, [setupRequired, isAuthenticated, isLoading, bootError])

  const handleSetupComplete = (token: string, username: string, role: string) => {
    setSetupRequired(false)
    login(token, { id: 0, username, role, has_2fa: false })
    void checkAuth()
  }

  const handleLogin = (token: string, username: string, role: string) => {
    login(token, { id: 0, username, role, has_2fa: false })
    void checkAuth()
  }

  if (appState === 'error') {
    return (
      <div className="min-h-screen bg-[#09090b] flex items-center justify-center p-6">
        <div className="max-w-md w-full bg-[#121214] border border-destructive/30 rounded-lg p-6 text-center space-y-4">
          <div className="text-xs font-mono uppercase tracking-widest text-destructive">Backend Unreachable</div>
          <p className="text-sm text-[#a1a1aa]">{bootError}</p>
          <button
            onClick={() => setBootAttempt((n) => n + 1)}
            className="px-4 py-2 bg-primary text-black text-xs font-bold uppercase tracking-wider rounded hover:bg-primary/90 transition-colors"
          >
            Retry Connection
          </button>
        </div>
      </div>
    )
  }

  if (appState === 'loading') {
    return (
      <div className="min-h-screen bg-[#09090b] flex items-center justify-center">
        <div className="flex flex-col items-center gap-4">
          <div className="size-16 flex items-center justify-center rounded-lg bg-primary/10 border border-primary/20 overflow-hidden animate-pulse">
            <img src="/fossilsafe-logo.svg" alt="FossilSafe" className="size-14 object-contain" />
          </div>
          <div className="text-xs text-[#71717a] font-mono uppercase tracking-widest">Initializing...</div>
        </div>
      </div>
    )
  }

  if (appState === 'setup') {
    return <SetupWizard onComplete={handleSetupComplete} />
  }

  if (appState === 'login') {
    return <LoginPage onLogin={handleLogin} />
  }

  return (
    <BrowserRouter>
      <Routes>
        <Route element={<AppLayout />}>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/tapes" element={<TapesPage />} />
          <Route path="/jobs" element={<JobsPage />} />
          <Route path="/schedules" element={<SchedulesPage />} />
          <Route path="/restore" element={<RestorePage />} />
          <Route path="/equipment" element={<EquipmentPage />} />
          <Route path="/self-test" element={<SelfTestPage />} />
          <Route path="/backup-sets" element={<BackupSetsPage />} />
          <Route path="/recovery" element={<RecoveryPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}

class ErrorBoundary extends React.Component<{ children: ReactNode }, { hasError: boolean, error: Error | null }> {
  constructor(props: { children: ReactNode }) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error) {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    console.error("Uncaught error:", error, errorInfo);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-black text-white p-8 flex flex-col items-center justify-center gap-4">
          <h1 className="text-2xl text-destructive-text font-bold uppercase tracking-wider">Application Error</h1>
          <p className="text-xs text-[#a1a1aa] max-w-md text-center">
            An unexpected rendering error occurred. You can retry the view or return safely to the dashboard.
          </p>
          <div id="error-boundary-message" className="bg-zinc-900 p-4 rounded border border-zinc-800 font-mono text-xs whitespace-pre-wrap max-w-2xl w-full overflow-auto max-h-64">
            {this.state.error?.toString()}
            {this.state.error?.stack ? `\n${this.state.error.stack}` : ''}
          </div>
          <div className="flex items-center gap-3 mt-2">
            <button
              type="button"
              onClick={() => this.setState({ hasError: false, error: null })}
              className="px-4 py-2 rounded bg-[#18181b] border border-[#27272a] hover:bg-[#27272a] text-white text-xs font-bold uppercase tracking-wider"
            >
              Retry View
            </button>
            <button
              type="button"
              onClick={() => {
                this.setState({ hasError: false, error: null });
                window.location.href = '/';
              }}
              className="px-4 py-2 rounded bg-primary hover:bg-green-400 text-black text-xs font-bold uppercase tracking-wider"
            >
              Return to Dashboard
            </button>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}

import { SocketProvider } from "@/contexts/SocketProvider"

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ErrorBoundary>
        <AuthProvider>
          <DemoModeProvider>
            <ToastProvider>
                <SocketProvider>
                  <AppContent />
                </SocketProvider>
              </ToastProvider>
          </DemoModeProvider>
        </AuthProvider>
      </ErrorBoundary>
    </QueryClientProvider>
  )
}

export default App

