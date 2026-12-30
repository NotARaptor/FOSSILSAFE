import { useState, useEffect, useCallback } from "react"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"
import { getErrorMessage } from "@/lib/errors"
import { AppIcon } from "@/components/ui/AppIcon"

interface SsoTabProps {
    isDemoMode: boolean
}

export default function SsoTab({ isDemoMode }: SsoTabProps) {
    const [ssoIssuer, setSsoIssuer] = useState('')
    const [ssoClientId, setSsoClientId] = useState('')
    const [ssoClientSecret, setSsoClientSecret] = useState('')
    const [ssoEnabled, setSsoEnabled] = useState(false)
    const [ssoGroupsClaim, setSsoGroupsClaim] = useState('groups')
    const [ssoRoleMapText, setSsoRoleMapText] = useState('{}')
    const [ssoLoading, setSsoLoading] = useState(false)
    const [ssoError, setSsoError] = useState('')
    const [ssoSuccess, setSsoSuccess] = useState('')

    const fetchSSOConfig = useCallback(async () => {
        if (isDemoMode) {
            setSsoIssuer('https://auth.demo.com')
            setSsoClientId('demo-client')
            setSsoClientSecret('********')
            setSsoEnabled(false)
            return
        }

        try {
            const res = await api.getSSOConfig()
            if (res.success && res.data) {
                setSsoIssuer(res.data.issuer || '')
                setSsoClientId(res.data.client_id || '')
                setSsoClientSecret(res.data.client_secret || '')
                setSsoEnabled(res.data.enabled || false)
                setSsoGroupsClaim(res.data.groups_claim || 'groups')
                setSsoRoleMapText(JSON.stringify(res.data.role_map || {}, null, 2))
            }
        } catch (err) {
            console.error(err)
        }
    }, [isDemoMode])

    useEffect(() => {
        void fetchSSOConfig()
    }, [fetchSSOConfig])

    const handleSSOSave = async () => {
        if (!ssoIssuer || !ssoClientId) {
            setSsoError('Issuer and Client ID are required')
            return
        }

        setSsoLoading(true)
        setSsoError('')
        setSsoSuccess('')

        try {
            let parsedRoleMap: Record<string, string> = {}
            try {
                const candidate = JSON.parse(ssoRoleMapText || '{}')
                if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
                    parsedRoleMap = candidate as Record<string, string>
                } else {
                    setSsoError('Role map must be a JSON object mapping SSO groups to roles')
                    setSsoLoading(false)
                    return
                }
            } catch {
                setSsoError('Role map contains invalid JSON')
                setSsoLoading(false)
                return
            }

            const res = await api.updateSSOConfig({
                issuer: ssoIssuer,
                client_id: ssoClientId,
                client_secret: ssoClientSecret,
                enabled: ssoEnabled,
                groups_claim: ssoGroupsClaim.trim() || 'groups',
                role_map: parsedRoleMap,
            })

            if (res.success) {
                setSsoSuccess('Configuration saved successfully')
            } else {
                setSsoError(res.error || 'Failed to save configuration')
            }
        } catch (err) {
            setSsoError(getErrorMessage(err, 'Network error'))
        } finally {
            setSsoLoading(false)
        }
    }

    return (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-8">
            <div className="lg:col-span-2 space-y-8">
                <div className="bg-[#121214] border border-[#27272a] rounded p-8 relative overflow-hidden">
                    <div className="absolute top-0 right-0 w-32 h-32 bg-gradient-to-br from-transparent to-primary/5 pointer-events-none"></div>

                    <div className="flex items-center justify-between mb-8">
                        <div>
                            <h2 className="text-xs font-bold text-white uppercase tracking-[0.25em]">OIDC Identity Provider</h2>
                            <p className="text-[10px] text-[#a1a1aa] mt-1.5 font-bold uppercase tracking-wider">
                                Authentication management & security tokens
                            </p>
                        </div>
                        <div className={cn(
                            "flex items-center gap-2 px-3 py-1 rounded border",
                            ssoEnabled ? "bg-primary/10 border-primary/20 text-primary" : "bg-[#27272a] border-[#3f3f46] text-[#a1a1aa]"
                        )}>
                            <span className="text-[9px] font-bold font-mono uppercase tracking-widest">
                                {ssoEnabled ? 'Active' : 'Not Configured'}
                            </span>
                        </div>
                    </div>

                    {ssoError && (
                        <div className="mb-6 p-3 rounded bg-destructive/10 border border-destructive/20 text-destructive text-xs">
                            {ssoError}
                        </div>
                    )}
                    {ssoSuccess && (
                        <div className="mb-6 p-3 rounded bg-primary/10 border border-primary/20 text-primary text-xs">
                            {ssoSuccess}
                        </div>
                    )}

                    <div className="space-y-6">
                        <div className="space-y-2">
                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] px-1">Issuer URL</label>
                            <input
                                className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 font-mono text-[11px] text-white focus:border-primary/50 outline-none transition-all"
                                type="text"
                                value={ssoIssuer}
                                onChange={(e) => setSsoIssuer(e.target.value)}
                                placeholder="https://auth.example.com"
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] px-1">Client ID</label>
                                <input
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 font-mono text-[11px] text-white focus:border-primary/50 outline-none transition-all"
                                    type="text"
                                    value={ssoClientId}
                                    onChange={(e) => setSsoClientId(e.target.value)}
                                    placeholder="fossilsafe-client"
                                />
                            </div>
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] px-1">Client Secret</label>
                                <input
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 font-mono text-[11px] text-white focus:border-primary/50 outline-none transition-all tracking-[0.5em]"
                                    type="password"
                                    value={ssoClientSecret}
                                    onChange={(e) => setSsoClientSecret(e.target.value)}
                                    placeholder="••••••••"
                                />
                            </div>
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] px-1">Groups Claim</label>
                                <input
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 font-mono text-[11px] text-white focus:border-primary/50 outline-none transition-all"
                                    type="text"
                                    value={ssoGroupsClaim}
                                    onChange={(e) => setSsoGroupsClaim(e.target.value)}
                                    placeholder="groups"
                                />
                            </div>
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] px-1">Role Map (JSON)</label>
                                <textarea
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-2 font-mono text-[11px] text-white focus:border-primary/50 outline-none transition-all min-h-[72px]"
                                    value={ssoRoleMapText}
                                    onChange={(e) => setSsoRoleMapText(e.target.value)}
                                    placeholder='{"admins": "admin", "ops": "operator"}'
                                />
                            </div>
                        </div>

                        <div className="pt-2">
                            <label className="flex items-center gap-3 cursor-pointer group">
                                <div className="relative">
                                    <input
                                        type="checkbox"
                                        className="sr-only peer"
                                        checked={ssoEnabled}
                                        onChange={(e) => setSsoEnabled(e.target.checked)}
                                    />
                                    <div className="w-9 h-5 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                                    <div className="absolute left-1 top-1 bg-white w-3 h-3 rounded-full transition-all peer-checked:left-5"></div>
                                </div>
                                <span className="text-[10px] font-bold text-[#a1a1aa] group-hover:text-white uppercase tracking-widest transition-colors">
                                    Enable SSO
                                </span>
                            </label>
                        </div>
                    </div>
                </div>

                <div className="flex justify-end gap-4">
                    <button
                        type="button"
                        onClick={handleSSOSave}
                        disabled={ssoLoading}
                        className={cn(
                            "px-8 py-3 bg-primary hover:bg-green-400 text-black font-bold rounded shadow-[0_4px_12px_rgba(25,230,100,0.2)] text-[10px] transition-all flex items-center gap-2 uppercase tracking-[0.2em]",
                            ssoLoading && "opacity-50 cursor-not-allowed"
                        )}
                    >
                        <AppIcon name="save" className="text-lg" />
                        {ssoLoading ? 'Saving...' : 'Save Configuration'}
                    </button>
                </div>
            </div>

            <div className="space-y-6">
                <div className="bg-[#121214] border border-[#27272a] rounded p-6">
                    <h3 className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.3em] mb-4">SSO Status</h3>
                    <div className="space-y-3 font-mono text-[10px]">
                        <div className="flex justify-between">
                            <span className="text-[#a1a1aa]">Enabled</span>
                            <span className={ssoEnabled ? "text-primary" : "text-white"}>{ssoEnabled ? 'Yes' : 'No'}</span>
                        </div>
                        <div className="flex justify-between">
                            <span className="text-[#a1a1aa]">Provider</span>
                            <span className="text-white">{(() => {
                                if (!ssoIssuer) return '—'
                                try {
                                    return new URL(ssoIssuer).hostname || ssoIssuer
                                } catch {
                                    return ssoIssuer
                                }
                            })()}</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    )
}
