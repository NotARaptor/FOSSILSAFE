import { useCallback, useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { useAuth } from '@/contexts/authStore'
import { useToast } from '@/contexts/toastStore'
import { AppIcon } from '@/components/ui/AppIcon'
import { cn } from '@/lib/utils'

interface AutopilotAlertItem {
    id: string
    level: string
    message: string
    job_id?: number | null
    timestamp?: string
    acknowledged?: number | boolean
}

interface AutopilotActionItem {
    id: number
    action_type: string
    target?: string | null
    status: string
    message?: string | null
    timestamp?: string
}

interface AutopilotSettings {
    auto_resolve_enabled: boolean
    destructive_automation_enabled: boolean
    max_retries: number
    retry_backoff_base: number
}

function useSafeRole(): string {
    try {
        return useAuth()?.user?.role ?? 'viewer'
    } catch {
        return 'viewer'
    }
}

export default function AutopilotPanel() {
    const role = useSafeRole()
    const isAdmin = role === 'admin'
    const canAcknowledge = role === 'admin' || role === 'operator'
    const { showToast } = useToast()

    const [loading, setLoading] = useState(true)
    const [status, setStatus] = useState<Record<string, unknown> | null>(null)
    const [nextAction, setNextAction] = useState<Record<string, unknown> | string | null>(null)
    const [settings, setSettings] = useState<AutopilotSettings | null>(null)
    const [autoResolve, setAutoResolve] = useState(false)
    const [destructiveEnabled, setDestructiveEnabled] = useState(false)
    const [saving, setSaving] = useState(false)
    const [alerts, setAlerts] = useState<AutopilotAlertItem[]>([])
    const [showAcknowledged, setShowAcknowledged] = useState(false)
    const [actions, setActions] = useState<AutopilotActionItem[]>([])
    const [error, setError] = useState<string | null>(null)
    const [ackingId, setAckingId] = useState<string | null>(null)

    const loadAll = useCallback(async () => {
        setLoading(true)
        setError(null)
        try {
            const [stRes, naRes, setRes, alRes, acRes] = await Promise.all([
                api.getAutopilotStatus(),
                api.getAutopilotNextAction(),
                api.getAutopilotSettings(),
                api.getAutopilotAlerts(showAcknowledged),
                api.getAutopilotActions(50),
            ])
            if (stRes.success && stRes.data) {
                setStatus(stRes.data.status || null)
            } else {
                setError(stRes.error || 'Autopilot status unavailable')
            }
            if (naRes.success && naRes.data) {
                setNextAction(naRes.data.action ?? null)
            }
            if (setRes.success && setRes.data?.settings) {
                setSettings(setRes.data.settings)
                setAutoResolve(Boolean(setRes.data.settings.auto_resolve_enabled))
                setDestructiveEnabled(Boolean(setRes.data.settings.destructive_automation_enabled))
            }
            if (alRes.success && alRes.data) {
                setAlerts(alRes.data.alerts || [])
            }
            if (acRes.success && acRes.data) {
                setActions(acRes.data.actions || [])
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Failed to load autopilot state')
        } finally {
            setLoading(false)
        }
    }, [showAcknowledged])

    useEffect(() => {
        void loadAll()
    }, [loadAll])

    const handleSaveSettings = async () => {
        if (!isAdmin) return
        setSaving(true)
        try {
            const res = await api.updateAutopilotSettings({
                auto_resolve_enabled: autoResolve,
                destructive_automation_enabled: destructiveEnabled,
            })
            if (res.success) {
                showToast('Autopilot settings updated', 'success')
                await loadAll()
            } else {
                showToast(res.error || 'Failed to update autopilot settings', 'error')
            }
        } finally {
            setSaving(false)
        }
    }

    const handleAcknowledge = async (alertId: string) => {
        if (!canAcknowledge) return
        setAckingId(alertId)
        try {
            const res = await api.acknowledgeAutopilotAlert(alertId)
            if (res.success) {
                showToast('Alert acknowledged', 'success')
                await loadAll()
            } else {
                showToast(res.error || 'Failed to acknowledge alert', 'error')
            }
        } finally {
            setAckingId(null)
        }
    }

    const nextActionText = (() => {
        if (!nextAction) return 'No operator action required'
        if (typeof nextAction === 'string') return nextAction
        return String(nextAction.message || nextAction.action || nextAction.description || JSON.stringify(nextAction))
    })()

    return (
        <section className="space-y-6 bg-[#121214] border border-[#27272a] rounded-lg p-6" data-testid="autopilot-panel">
            <div className="flex items-center justify-between gap-4 border-b border-[#27272a] pb-4">
                <div>
                    <h2 className="text-sm font-bold text-white uppercase tracking-wider flex items-center gap-2">
                        <AppIcon name="smart_toy" className="text-primary text-lg" />
                        Autopilot Operations
                    </h2>
                    <p className="text-xs text-[#a1a1aa] mt-1">
                        Automated retry posture, operator action prompts, alerts, and recent autopilot decisions.
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => void loadAll()}
                    disabled={loading}
                    className="px-3 py-1.5 rounded bg-[#18181b] border border-[#27272a] hover:border-primary/40 text-[10px] font-bold uppercase tracking-wider text-[#a1a1aa] hover:text-white disabled:opacity-50"
                >
                    {loading ? 'Refreshing...' : 'Refresh'}
                </button>
            </div>

            {error && (
                <div role="alert" className="p-3 rounded bg-amber-500/10 border border-amber-500/30 text-amber-200 text-xs">
                    {error}
                </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="p-4 rounded bg-black/30 border border-[#27272a] space-y-2">
                    <div className="text-[10px] font-bold uppercase tracking-widest text-[#a1a1aa]">Current Status</div>
                    <div className="text-xs font-mono text-white">
                        {status ? String(status.state || status.status || (status.running ? 'running' : 'idle')) : 'Unavailable'}
                    </div>
                    <div className="text-[11px] text-[#a1a1aa]">
                        Next action: <span className="text-white">{nextActionText}</span>
                    </div>
                    {settings && (
                        <div className="text-[11px] text-[#a1a1aa] font-mono pt-1">
                            Max retries: {settings.max_retries} · Backoff base: {settings.retry_backoff_base}s
                        </div>
                    )}
                </div>

                <div className="p-4 rounded bg-black/30 border border-[#27272a] space-y-3">
                    <div className="text-[10px] font-bold uppercase tracking-widest text-[#a1a1aa]">Policy Controls</div>
                    <label className="flex items-center justify-between gap-3 text-xs text-white">
                        <span>Auto-resolve recoverable issues</span>
                        <input
                            type="checkbox"
                            checked={autoResolve}
                            disabled={!isAdmin || saving}
                            onChange={(e) => setAutoResolve(e.target.checked)}
                        />
                    </label>
                    <label className="flex items-center justify-between gap-3 text-xs text-white">
                        <span>Allow destructive automation</span>
                        <input
                            type="checkbox"
                            checked={destructiveEnabled}
                            disabled={!isAdmin || saving}
                            onChange={(e) => setDestructiveEnabled(e.target.checked)}
                        />
                    </label>
                    {isAdmin ? (
                        <button
                            type="button"
                            onClick={() => void handleSaveSettings()}
                            disabled={saving || loading}
                            className="px-3 py-1.5 rounded bg-primary hover:bg-green-400 text-black text-[10px] font-bold uppercase tracking-widest disabled:opacity-50"
                        >
                            {saving ? 'Saving...' : 'Save Autopilot Settings'}
                        </button>
                    ) : (
                        <p className="text-[11px] text-[#a1a1aa]">Administrator role required to change autopilot policy.</p>
                    )}
                </div>
            </div>

            <div className="space-y-3">
                <div className="flex items-center justify-between">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-white">Alerts ({alerts.length})</h3>
                    <label className="flex items-center gap-2 text-[11px] text-[#a1a1aa] cursor-pointer">
                        <input
                            type="checkbox"
                            checked={showAcknowledged}
                            onChange={(e) => setShowAcknowledged(e.target.checked)}
                        />
                        Show acknowledged
                    </label>
                </div>
                {alerts.length === 0 ? (
                    <div className="p-4 rounded bg-black/20 border border-[#27272a] text-xs text-[#a1a1aa]">
                        No {showAcknowledged ? 'acknowledged' : 'active'} autopilot alerts.
                    </div>
                ) : (
                    <div className="space-y-2">
                        {alerts.map((alert) => (
                            <div
                                key={alert.id}
                                className="flex flex-wrap items-center justify-between gap-3 p-3 rounded bg-black/30 border border-[#27272a] text-xs"
                            >
                                <div className="space-y-0.5">
                                    <div className="flex items-center gap-2">
                                        <span className={cn(
                                            'px-1.5 py-0.5 rounded text-[10px] font-bold uppercase',
                                            alert.level === 'critical' || alert.level === 'error'
                                                ? 'bg-red-500/20 text-red-300'
                                                : alert.level === 'warning'
                                                    ? 'bg-amber-500/20 text-amber-300'
                                                    : 'bg-blue-500/20 text-blue-300'
                                        )}>
                                            {alert.level}
                                        </span>
                                        <span className="text-white">{alert.message}</span>
                                    </div>
                                    {alert.timestamp && (
                                        <div className="text-[10px] font-mono text-[#a1a1aa]">{alert.timestamp}</div>
                                    )}
                                </div>
                                {!alert.acknowledged && canAcknowledge && (
                                    <button
                                        type="button"
                                        disabled={ackingId === alert.id}
                                        onClick={() => void handleAcknowledge(alert.id)}
                                        className="px-2.5 py-1 rounded bg-[#18181b] border border-[#27272a] hover:border-primary/50 text-[10px] font-bold uppercase tracking-wider text-white disabled:opacity-50"
                                    >
                                        {ackingId === alert.id ? 'Saving...' : 'Acknowledge'}
                                    </button>
                                )}
                            </div>
                        ))}
                    </div>
                )}
            </div>

            <div className="space-y-2">
                <h3 className="text-xs font-bold uppercase tracking-wider text-white">Recent Actions ({actions.length})</h3>
                {actions.length === 0 ? (
                    <div className="p-4 rounded bg-black/20 border border-[#27272a] text-xs text-[#a1a1aa]">
                        No autopilot actions recorded.
                    </div>
                ) : (
                    <div className="overflow-x-auto border border-[#27272a] rounded">
                        <table className="w-full text-left text-xs">
                            <thead className="bg-black/40 text-[10px] uppercase tracking-wider text-[#a1a1aa]">
                                <tr>
                                    <th className="px-3 py-2">Time</th>
                                    <th className="px-3 py-2">Action</th>
                                    <th className="px-3 py-2">Target</th>
                                    <th className="px-3 py-2">Status</th>
                                    <th className="px-3 py-2">Message</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-[#27272a]">
                                {actions.slice(0, 20).map((act) => (
                                    <tr key={act.id} className="bg-black/10">
                                        <td className="px-3 py-2 font-mono text-[10px] text-[#a1a1aa] whitespace-nowrap">{act.timestamp || '--'}</td>
                                        <td className="px-3 py-2 text-white font-mono text-[11px]">{act.action_type}</td>
                                        <td className="px-3 py-2 text-[#a1a1aa] font-mono text-[11px]">{act.target || '--'}</td>
                                        <td className="px-3 py-2 text-white">{act.status}</td>
                                        <td className="px-3 py-2 text-[#a1a1aa]">{act.message || '--'}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                )}
            </div>
        </section>
    )
}
