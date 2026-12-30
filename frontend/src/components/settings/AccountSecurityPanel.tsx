import { useCallback, useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { useAuth } from '@/contexts/authStore'
import { useToast } from '@/contexts/toastStore'
import { AppIcon } from '@/components/ui/AppIcon'

interface AccountSecurityPanelProps {
    isDemoMode?: boolean
}

export default function AccountSecurityPanel({ isDemoMode = false }: AccountSecurityPanelProps) {
    const { user, logout } = useAuth()
    const { showToast } = useToast()

    const [currentPassword, setCurrentPassword] = useState('')
    const [newPassword, setNewPassword] = useState('')
    const [confirmPassword, setConfirmPassword] = useState('')
    const [pwSaving, setPwSaving] = useState(false)
    const [pwError, setPwError] = useState<string | null>(null)

    const [remainingCodes, setRemainingCodes] = useState<number | null>(null)
    const [regenPassword, setRegenPassword] = useState('')
    const [regenTotp, setRegenTotp] = useState('')
    const [regenLoading, setRegenLoading] = useState(false)
    const [regenError, setRegenError] = useState<string | null>(null)
    const [freshCodes, setFreshCodes] = useState<string[] | null>(null)

    const fetchStatus = useCallback(async () => {
        if (isDemoMode || !user?.has_2fa) {
            setRemainingCodes(isDemoMode && user?.has_2fa ? 8 : null)
            return
        }
        try {
            const res = await api.getRecoveryCodesStatus()
            if (res.success && res.data) {
                setRemainingCodes(res.data.remaining)
            }
        } catch {
            // Keep null on transient failure
        }
    }, [isDemoMode, user?.has_2fa])

    useEffect(() => {
        void fetchStatus()
    }, [fetchStatus])

    const handleChangePassword = async (e: React.FormEvent) => {
        e.preventDefault()
        setPwError(null)
        if (!currentPassword || !newPassword) {
            setPwError('Current and new passwords are required')
            return
        }
        if (newPassword !== confirmPassword) {
            setPwError('New passwords do not match')
            return
        }
        if (isDemoMode) {
            showToast('Demo Mode: password change simulated', 'info')
            setCurrentPassword('')
            setNewPassword('')
            setConfirmPassword('')
            return
        }
        setPwSaving(true)
        try {
            const res = await api.changePassword(currentPassword, newPassword)
            if (res.success) {
                showToast('Password changed. Please sign in again.', 'success')
                setCurrentPassword('')
                setNewPassword('')
                setConfirmPassword('')
                await logout()
            } else {
                setPwError(res.error || 'Failed to change password')
            }
        } finally {
            setPwSaving(false)
        }
    }

    const handleRegenerateCodes = async (e: React.FormEvent) => {
        e.preventDefault()
        setRegenError(null)
        if (!regenPassword || !regenTotp.trim()) {
            setRegenError('Current password and TOTP code are required')
            return
        }
        if (isDemoMode) {
            setFreshCodes(['ABCD2-EFGH3', 'JKLM4-NPQR5'])
            setRemainingCodes(2)
            return
        }
        setRegenLoading(true)
        try {
            const res = await api.regenerateRecoveryCodes(regenPassword, regenTotp.trim())
            if (res.success && res.data) {
                setFreshCodes(res.data.recovery_codes)
                setRemainingCodes(res.data.remaining)
                setRegenPassword('')
                setRegenTotp('')
                showToast('New recovery codes generated. Store them securely.', 'success')
            } else {
                setRegenError(res.error || 'Failed to regenerate recovery codes')
            }
        } finally {
            setRegenLoading(false)
        }
    }

    const handleCopyCodes = async () => {
        if (!freshCodes) return
        try {
            await navigator.clipboard.writeText(freshCodes.join('\n'))
            showToast('Recovery codes copied to clipboard', 'success')
        } catch {
            showToast('Copy failed; select and copy manually', 'warning')
        }
    }

    return (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-8 mt-8" data-testid="account-security-panel">
            <form onSubmit={handleChangePassword} className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-4">
                <div>
                    <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em] flex items-center gap-2">
                        <AppIcon name="password" className="text-primary text-base" />
                        Change Password
                    </h3>
                    <p className="text-[10px] text-[#a1a1aa] mt-1">
                        Changing your password signs out all active sessions and disconnects live event streams.
                    </p>
                </div>

                {pwError && (
                    <div role="alert" className="p-2.5 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs">
                        {pwError}
                    </div>
                )}

                <div className="space-y-2">
                    <label htmlFor="sec-current-pw" className="block text-[10px] font-bold uppercase tracking-widest text-[#a1a1aa]">Current Password</label>
                    <input
                        id="sec-current-pw"
                        type="password"
                        value={currentPassword}
                        onChange={(e) => setCurrentPassword(e.target.value)}
                        autoComplete="current-password"
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                    />
                </div>
                <div className="space-y-2">
                    <label htmlFor="sec-new-pw" className="block text-[10px] font-bold uppercase tracking-widest text-[#a1a1aa]">New Password</label>
                    <input
                        id="sec-new-pw"
                        type="password"
                        value={newPassword}
                        onChange={(e) => setNewPassword(e.target.value)}
                        autoComplete="new-password"
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                    />
                </div>
                <div className="space-y-2">
                    <label htmlFor="sec-confirm-pw" className="block text-[10px] font-bold uppercase tracking-widest text-[#a1a1aa]">Confirm New Password</label>
                    <input
                        id="sec-confirm-pw"
                        type="password"
                        value={confirmPassword}
                        onChange={(e) => setConfirmPassword(e.target.value)}
                        autoComplete="new-password"
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                    />
                </div>
                <button
                    type="submit"
                    disabled={pwSaving}
                    className="px-4 py-2 bg-primary hover:bg-green-400 text-black font-bold rounded text-[10px] uppercase tracking-[0.2em] disabled:opacity-50"
                >
                    {pwSaving ? 'Updating...' : 'Update Password'}
                </button>
            </form>

            <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-4">
                <div>
                    <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em] flex items-center gap-2">
                        <AppIcon name="key" className="text-primary text-base" />
                        2FA Recovery Codes
                    </h3>
                    <p className="text-[10px] text-[#a1a1aa] mt-1">
                        Single-use backup codes for signing in if your authenticator device is unavailable.
                    </p>
                </div>

                {!user?.has_2fa ? (
                    <div className="p-3 rounded bg-black/30 border border-[#27272a] text-xs text-[#a1a1aa]">
                        Two-factor authentication is not currently enabled on your account.
                    </div>
                ) : (
                    <>
                        <div className="text-xs font-mono text-white">
                            Unused codes remaining: <span className="text-primary font-bold">{remainingCodes ?? '--'}</span>
                        </div>

                        {freshCodes && (
                            <div className="p-3 rounded bg-amber-500/10 border border-amber-500/40 space-y-2">
                                <div className="text-[10px] font-bold uppercase tracking-wider text-amber-300">
                                    Save these codes now — they will not be shown again
                                </div>
                                <pre className="grid grid-cols-2 gap-1 text-xs font-mono text-white bg-black/40 p-2 rounded">
                                    {freshCodes.map((c) => <span key={c}>{c}</span>)}
                                </pre>
                                <button
                                    type="button"
                                    onClick={() => void handleCopyCodes()}
                                    className="px-3 py-1 rounded bg-[#18181b] border border-[#27272a] text-[10px] font-bold uppercase tracking-wider text-white hover:border-primary/40"
                                >
                                    Copy Codes
                                </button>
                            </div>
                        )}

                        <form onSubmit={handleRegenerateCodes} className="space-y-3">
                            {regenError && (
                                <div role="alert" className="p-2.5 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs">
                                    {regenError}
                                </div>
                            )}
                            <input
                                type="password"
                                aria-label="Current password for recovery code regeneration"
                                placeholder="Current password"
                                value={regenPassword}
                                onChange={(e) => setRegenPassword(e.target.value)}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                            />
                            <input
                                type="text"
                                aria-label="6-digit TOTP code"
                                placeholder="6-digit authenticator code"
                                value={regenTotp}
                                onChange={(e) => setRegenTotp(e.target.value.replace(/\D/g, '').slice(0, 6))}
                                maxLength={6}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm font-mono text-white focus:border-primary/50 outline-none"
                            />
                            <button
                                type="submit"
                                disabled={regenLoading}
                                className="px-4 py-2 bg-[#18181b] border border-[#27272a] hover:border-primary/50 text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] disabled:opacity-50"
                            >
                                {regenLoading ? 'Generating...' : 'Regenerate Recovery Codes'}
                            </button>
                        </form>
                    </>
                )}
            </div>
        </div>
    )
}
