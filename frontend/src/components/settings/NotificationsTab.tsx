import { useState, useEffect, useCallback } from "react"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"
import { useToast } from "@/contexts/toastStore"
import { AppIcon } from "@/components/ui/AppIcon"

const DEFAULT_NOTIFICATION_CONFIG = {
    smtp: { enabled: false, host: '', port: 587, user: '', password: '', encryption: 'starttls' },
    webhook: { enabled: false, webhook_url: '', webhook_type: 'generic' },
    snmp: { enabled: false, target_host: '', port: 162, community: 'public' },
}

interface NotificationConfigState {
    smtp: { enabled: boolean; host: string; port: number; user: string; password: string; encryption: string }
    webhook: { enabled: boolean; webhook_url: string; webhook_type: string }
    snmp: { enabled: boolean; target_host: string; port: number; community: string }
}

function mergeNotificationSettings(raw: unknown): NotificationConfigState {
    const src = (raw && typeof raw === 'object' ? raw : {}) as Partial<NotificationConfigState>
    return {
        smtp: { ...DEFAULT_NOTIFICATION_CONFIG.smtp, ...(src.smtp || {}) },
        webhook: { ...DEFAULT_NOTIFICATION_CONFIG.webhook, ...(src.webhook || {}) },
        snmp: { ...DEFAULT_NOTIFICATION_CONFIG.snmp, ...(src.snmp || {}) },
    }
}

interface NotificationsTabProps {
    isDemoMode: boolean
}

export default function NotificationsTab({ isDemoMode }: NotificationsTabProps) {
    const { showToast } = useToast()
    const [notificationConfig, setNotificationConfig] = useState<NotificationConfigState>(() => mergeNotificationSettings(null))
    const [notifLoading, setNotifLoading] = useState(false)
    const [notifSuccess, setNotifSuccess] = useState('')
    const [notifError, setNotifError] = useState('')
    const [testingProvider, setTestingProvider] = useState<string | null>(null)

    const fetchNotificationSettings = useCallback(async () => {
        if (isDemoMode) {
            setNotificationConfig(mergeNotificationSettings({
                smtp: { enabled: true, host: 'smtp.demo.com', port: 587, user: 'backup@demo.com', password: 'password', encryption: 'ssl' },
                webhook: { enabled: false, webhook_url: 'https://discord.com/api/webhooks/...', webhook_type: 'discord' },
                snmp: { enabled: false, target_host: '10.0.0.5', port: 162, community: 'fs-public' },
            }))
            return
        }

        setNotifLoading(true)
        try {
            const res = await api.getNotificationSettings()
            if (res.success && res.data?.settings) {
                setNotificationConfig(mergeNotificationSettings(res.data.settings))
            }
        } catch (err) {
            console.error(err)
        } finally {
            setNotifLoading(false)
        }
    }, [isDemoMode])

    useEffect(() => {
        void fetchNotificationSettings()
    }, [fetchNotificationSettings])

    const handleNotifSave = async () => {
        setNotifLoading(true)
        setNotifError('')
        setNotifSuccess('')
        try {
            const res = await api.updateNotificationSettings(notificationConfig)
            if (res.success) {
                setNotifSuccess('Notification settings saved')
                showToast('Notification settings saved', 'success')
            } else {
                setNotifError(res.error || 'Failed to save settings')
            }
        } catch {
            setNotifError('Network error')
        } finally {
            setNotifLoading(false)
        }
    }

    const handleTestNotif = async (provider: 'smtp' | 'webhook' | 'snmp') => {
        setTestingProvider(provider)
        try {
            const res = await api.testNotification(provider)
            if (res.success) {
                showToast(`Test for ${provider.toUpperCase()} successful: ${res.data?.message || 'Sent'}`, 'success')
            } else {
                showToast(`Test for ${provider.toUpperCase()} failed: ${res.error || 'Unknown error'}`, 'error')
            }
        } catch {
            showToast('Test failed: Network error', 'error')
        } finally {
            setTestingProvider(null)
        }
    }

    return (
        <div className="space-y-8">
            <header className="flex items-center justify-between">
                <div>
                    <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Notification Settings</h3>
                    <p className="text-[10px] text-[#a1a1aa] mt-1 font-bold uppercase tracking-wider">
                        Configure system alerts and status updates
                    </p>
                </div>
                <button
                    type="button"
                    onClick={handleNotifSave}
                    disabled={notifLoading}
                    className={cn(
                        "px-6 py-2 bg-primary hover:bg-green-400 text-black font-bold rounded text-[10px] uppercase tracking-[0.2em] shadow-[0_4px_12px_rgba(25,230,100,0.2)] transition-all flex items-center gap-2",
                        notifLoading && "opacity-50 cursor-not-allowed"
                    )}
                >
                    <AppIcon name="save" className="text-sm" />
                    {notifLoading ? 'Saving...' : 'Save Settings'}
                </button>
            </header>

            {notifSuccess && (
                <div className="p-3 rounded bg-primary/10 border border-primary/20 text-primary text-xs font-bold animate-in fade-in slide-in-from-top-1">
                    {notifSuccess}
                </div>
            )}
            {notifError && (
                <div className="p-3 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs font-bold animate-in fade-in slide-in-from-top-1">
                    {notifError}
                </div>
            )}

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
                {/* SMTP Settings */}
                <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-6">
                    <div className="flex items-center justify-between border-b border-[#27272a] pb-4">
                        <div className="flex items-center gap-2">
                            <AppIcon name="mail" className="text-primary text-lg" />
                            <h4 className="text-[10px] font-bold text-white uppercase tracking-[0.2em]">SMTP (Email Alerts)</h4>
                        </div>
                        <label className="flex items-center gap-3 cursor-pointer group">
                            <div className="relative">
                                <input
                                    type="checkbox"
                                    className="sr-only peer"
                                    checked={notificationConfig.smtp.enabled}
                                    onChange={(e) => setNotificationConfig({ ...notificationConfig, smtp: { ...notificationConfig.smtp, enabled: e.target.checked } })}
                                />
                                <div className="w-9 h-5 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                                <div className="absolute left-1 top-1 bg-white w-3 h-3 rounded-full transition-all peer-checked:left-5"></div>
                            </div>
                            <span className="text-[9px] font-bold text-[#a1a1aa] group-hover:text-white uppercase tracking-widest transition-colors">
                                Enabled
                            </span>
                        </label>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <div className="space-y-2">
                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">SMTP Host</label>
                            <input
                                type="text"
                                value={notificationConfig.smtp.host}
                                onChange={(e) => setNotificationConfig({ ...notificationConfig, smtp: { ...notificationConfig.smtp, host: e.target.value } })}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none transition-all"
                                placeholder="smtp.example.com"
                            />
                        </div>
                        <div className="space-y-2">
                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Port</label>
                            <input
                                type="number"
                                value={notificationConfig.smtp.port}
                                onChange={(e) => setNotificationConfig({ ...notificationConfig, smtp: { ...notificationConfig.smtp, port: Number(e.target.value) } })}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none transition-all"
                            />
                        </div>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <div className="space-y-2">
                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Username</label>
                            <input
                                type="text"
                                value={notificationConfig.smtp.user}
                                onChange={(e) => setNotificationConfig({ ...notificationConfig, smtp: { ...notificationConfig.smtp, user: e.target.value } })}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs text-white focus:border-primary/50 outline-none transition-all"
                            />
                        </div>
                        <div className="space-y-2">
                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Password</label>
                            <input
                                type="password"
                                value={notificationConfig.smtp.password}
                                onChange={(e) => setNotificationConfig({ ...notificationConfig, smtp: { ...notificationConfig.smtp, password: e.target.value } })}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs text-white focus:border-primary/50 outline-none transition-all tracking-[0.3em]"
                                placeholder="••••••••"
                            />
                        </div>
                    </div>

                    <div className="flex items-center justify-between pt-2">
                        <button
                            type="button"
                            onClick={() => handleTestNotif('smtp')}
                            disabled={testingProvider === 'smtp' || !notificationConfig.smtp.host}
                            className="px-4 py-2 bg-[#18181b] border border-[#27272a] text-[#a1a1aa] hover:text-white rounded text-[9px] font-bold uppercase tracking-widest transition-all flex items-center gap-2 disabled:opacity-30"
                        >
                            <AppIcon name={testingProvider === 'smtp' ? 'sync' : 'send'} className={cn("text-[16px]", testingProvider === 'smtp' && "animate-spin")} />
                            {testingProvider === 'smtp' ? 'Testing...' : 'Test Connection'}
                        </button>
                        <div className="flex items-center gap-4">
                            <span className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest">Encryption:</span>
                            <select
                                value={notificationConfig.smtp.encryption}
                                onChange={(e) => setNotificationConfig({ ...notificationConfig, smtp: { ...notificationConfig.smtp, encryption: e.target.value } })}
                                className="bg-black/40 border border-[#27272a] rounded text-[10px] text-white px-2 py-1 outline-none font-mono"
                            >
                                <option value="none">None</option>
                                <option value="starttls">STARTTLS</option>
                                <option value="ssl">SSL/TLS</option>
                            </select>
                        </div>
                    </div>
                </div>

                {/* SNMP Settings */}
                <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-6 relative overflow-hidden">
                    <div className="flex items-center justify-between border-b border-[#27272a] pb-4">
                        <div className="flex items-center gap-2">
                            <AppIcon name="settings_input_component" className="text-primary text-lg" />
                            <h4 className="text-[10px] font-bold text-white uppercase tracking-[0.2em]">SNMP Traps</h4>
                        </div>
                        <label className="flex items-center gap-3 cursor-pointer group">
                            <div className="relative">
                                <input
                                    type="checkbox"
                                    className="sr-only peer"
                                    checked={notificationConfig.snmp.enabled}
                                    onChange={(e) => setNotificationConfig({ ...notificationConfig, snmp: { ...notificationConfig.snmp, enabled: e.target.checked } })}
                                />
                                <div className="w-9 h-5 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                                <div className="absolute left-1 top-1 bg-white w-3 h-3 rounded-full transition-all peer-checked:left-5"></div>
                            </div>
                            <span className="text-[9px] font-bold text-[#a1a1aa] group-hover:text-white uppercase tracking-widest transition-colors">
                                Enabled
                            </span>
                        </label>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <div className="space-y-2">
                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Target Host</label>
                            <input
                                type="text"
                                value={notificationConfig.snmp.target_host}
                                onChange={(e) => setNotificationConfig({ ...notificationConfig, snmp: { ...notificationConfig.snmp, target_host: e.target.value } })}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none transition-all"
                                placeholder="10.0.0.1"
                            />
                        </div>
                        <div className="space-y-2">
                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Community String</label>
                            <input
                                type="text"
                                value={notificationConfig.snmp.community}
                                onChange={(e) => setNotificationConfig({ ...notificationConfig, snmp: { ...notificationConfig.snmp, community: e.target.value } })}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none transition-all"
                            />
                        </div>
                    </div>

                    <div className="pt-2">
                        <button
                            type="button"
                            onClick={() => handleTestNotif('snmp')}
                            disabled={testingProvider === 'snmp' || !notificationConfig.snmp.target_host}
                            className="px-4 py-2 bg-[#18181b] border border-[#27272a] text-[#a1a1aa] hover:text-white rounded text-[9px] font-bold uppercase tracking-widest transition-all flex items-center gap-2 disabled:opacity-30"
                        >
                            <AppIcon name={testingProvider === 'snmp' ? 'sync' : 'send'} className={cn("text-[16px]", testingProvider === 'snmp' && "animate-spin")} />
                            {testingProvider === 'snmp' ? 'Testing...' : 'Test Traps'}
                        </button>
                    </div>
                </div>
            </div>
        </div>
    )
}
