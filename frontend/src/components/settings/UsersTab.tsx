import { useState, useEffect, useCallback } from "react"
import { cn } from "@/lib/utils"
import { api, User } from "@/lib/api"
import { useAuth } from "@/contexts/authStore"
import { useToast } from "@/contexts/toastStore"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"
import { OpenConfirmFn } from "./types"

interface ApiKeyItem {
    id: number
    name: string
    key_prefix: string
    role: 'admin' | 'operator' | 'viewer'
    created_at: string
    expires_at?: string | null
    revoked_at?: string | null
    last_used_at?: string | null
}

interface UsersTabProps {
    isDemoMode: boolean
    openConfirm: OpenConfirmFn
    onOpenAddUser: () => void
    refreshKey: number
}

export default function UsersTab({ isDemoMode, openConfirm, onOpenAddUser, refreshKey }: UsersTabProps) {
    const { user: currentUser } = useAuth()
    const { showToast } = useToast()
    const [users, setUsers] = useState<Array<Partial<User> & { id: number; username: string; role: 'admin' | 'operator' | 'viewer'; is_active: boolean; has_2fa: boolean }>>([])
    const [openUserMenu, setOpenUserMenu] = useState<number | null>(null)
    const [error, setError] = useState<string | null>(null)
    const [resetPwUser, setResetPwUser] = useState<{ id: number; username: string } | null>(null)
    const [resetPwValue, setResetPwValue] = useState('')
    const [resetPwSaving, setResetPwSaving] = useState(false)

    const [apiKeys, setApiKeys] = useState<ApiKeyItem[]>([])
    const [createKeyOpen, setCreateKeyOpen] = useState(false)
    const [newKeyName, setNewKeyName] = useState('')
    const [newKeyRole, setNewKeyRole] = useState<'admin' | 'operator' | 'viewer'>('viewer')
    const [newKeyExpiry, setNewKeyExpiry] = useState('90')
    const [creatingKey, setCreatingKey] = useState(false)
    const [revealedKey, setRevealedKey] = useState<string | null>(null)

    const fetchUsers = useCallback(async () => {
        if (isDemoMode) {
            setUsers([
                { id: 1, username: 'admin', role: 'admin', is_active: true, has_2fa: true },
                { id: 2, username: 'operator1', role: 'operator', is_active: true, has_2fa: false },
            ])
            setError(null)
            return
        }
        setError(null)
        const res = await api.getUsers()
        if (res.success && res.data) {
            setUsers(res.data.users)
        } else if (res.error) {
            setError(res.error)
        }
    }, [isDemoMode])

    const fetchApiKeys = useCallback(async () => {
        if (isDemoMode || currentUser?.role !== 'admin') {
            setApiKeys([])
            return
        }
        try {
            const res = await api.listApiKeys()
            if (res.success && res.data) {
                setApiKeys(res.data.api_keys || [])
            }
        } catch {
            // Leave empty if unavailable
        }
    }, [isDemoMode, currentUser?.role])

    useEffect(() => {
        let cancelled = false
        queueMicrotask(() => {
            if (!cancelled) {
                void fetchUsers()
                void fetchApiKeys()
            }
        })
        return () => {
            cancelled = true
        }
    }, [fetchUsers, fetchApiKeys, refreshKey])

    const handleAdminResetPassword = async (e: React.FormEvent) => {
        e.preventDefault()
        if (!resetPwUser || !resetPwValue) return
        setResetPwSaving(true)
        try {
            const res = await api.adminResetPassword(resetPwUser.id, resetPwValue)
            if (res.success) {
                showToast(`Password reset for ${resetPwUser.username}`, 'success')
                setResetPwUser(null)
                setResetPwValue('')
            } else {
                showToast(res.error || 'Failed to reset password', 'error')
            }
        } finally {
            setResetPwSaving(false)
        }
    }

    const handleCreateApiKey = async (e: React.FormEvent) => {
        e.preventDefault()
        if (!newKeyName.trim()) return
        setCreatingKey(true)
        try {
            const parsedDays = newKeyExpiry.trim() ? Number.parseInt(newKeyExpiry.trim(), 10) : null
            const res = await api.createApiKey({
                name: newKeyName.trim(),
                role: newKeyRole,
                expires_in_days: Number.isFinite(parsedDays as number) ? parsedDays : null,
            })
            if (res.success && res.data) {
                setRevealedKey(res.data.key)
                setNewKeyName('')
                setNewKeyRole('viewer')
                setNewKeyExpiry('90')
                void fetchApiKeys()
                showToast('API key created — copy it now', 'success')
            } else {
                showToast(res.error || 'Failed to create API key', 'error')
            }
        } finally {
            setCreatingKey(false)
        }
    }

    const handleRevokeApiKey = (key: ApiKeyItem) => {
        openConfirm({
            title: 'Revoke API Key',
            message: `Revoke API key "${key.name}" (prefix ${key.key_prefix})? Clients using this key will lose access immediately.`,
            variant: 'danger',
            confirmText: 'Revoke Key',
            onConfirm: async () => {
                const res = await api.revokeApiKey(key.id)
                if (res.success) {
                    showToast(`Revoked API key ${key.name}`, 'success')
                    void fetchApiKeys()
                } else {
                    showToast(res.error || 'Failed to revoke API key', 'error')
                }
            },
        })
    }

    const handleReset2FA = (userId: number, username: string) => {
        openConfirm({
            title: 'Reset 2FA',
            message: `Are you sure you want to reset 2FA for user ${username}? They will need to set it up again on next login.`,
            variant: 'warning',
            onConfirm: async () => {
                if (isDemoMode) {
                    showToast(`Demo Mode: 2FA reset for ${username}`, 'info')
                    return
                }
                const res = await api.disable2FA(userId)
                if (res.success) {
                    showToast(`2FA disabled for ${username}`, 'success')
                    void fetchUsers()
                } else {
                    showToast('Failed to reset 2FA: ' + (res.error || 'Unknown error'), 'error')
                }
            },
        })
    }

    const handleDeleteUser = (userId: number, username: string) => {
        if (currentUser && userId === currentUser.id) {
            openConfirm({
                title: 'Operation Denied',
                message: 'You cannot delete your own administrative account. Please use another admin account to perform this action if necessary.',
                variant: 'warning',
                onConfirm: () => {},
            })
            return
        }

        openConfirm({
            title: 'Delete User',
            message: `CRITICAL: Are you sure you want to PERMANENTLY DELETE user ${username}? This action cannot be undone.`,
            variant: 'danger',
            confirmText: 'Delete User',
            onConfirm: async () => {
                if (isDemoMode) {
                    showToast(`Demo Mode: User ${username} deleted.`, 'info')
                    setUsers(prev => prev.filter(u => u.id !== userId))
                    return
                }
                const res = await api.deleteUser(userId)
                if (res.success) {
                    showToast(`User ${username} deleted`, 'success')
                    void fetchUsers()
                } else {
                    showToast('Failed to delete user: ' + (res.error || 'Unknown error'), 'error')
                }
            },
        })
    }

    return (
        <div className="space-y-6">
            <div className="flex items-center justify-between">
                <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">User Management</h3>
                <button
                    type="button"
                    onClick={onOpenAddUser}
                    className="px-4 py-2 bg-primary hover:bg-green-400 text-black font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center gap-2"
                >
                    <AppIcon name="person_add" className="text-sm" />
                    Add User
                </button>
            </div>

            {error && (
                <div role="alert" className="p-3 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs">
                    {error}
                </div>
            )}

            <div className="bg-[#121214] border border-[#27272a] rounded">
                <table className="w-full text-left text-xs">
                    <thead className="bg-[#18181b] text-[9px] font-bold uppercase tracking-widest text-[#a1a1aa] border-b border-[#27272a]">
                        <tr>
                            <th className="px-4 py-4">Username</th>
                            <th className="px-4 py-4">Role</th>
                            <th className="px-4 py-4">Status</th>
                            <th className="px-4 py-4">2FA</th>
                            <th className="px-4 py-4 w-12"></th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-[#27272a]">
                        {users.map((user, i) => (
                            <tr key={user.id ?? i} className="group hover:bg-white/[0.02] transition-colors">
                                <td className="px-4 py-4 font-mono text-white">{user.username}</td>
                                <td className="px-4 py-4 text-[10px] uppercase tracking-widest text-[#a1a1aa]">{user.role}</td>
                                <td className="px-4 py-4">
                                    <span className={cn("text-[10px] font-bold uppercase tracking-widest", user.is_active ? "text-primary" : "text-destructive")}>
                                        {user.is_active ? 'Active' : 'Disabled'}
                                    </span>
                                </td>
                                <td className="px-4 py-4">
                                    {user.has_2fa ? (
                                        <AppIcon name="verified_user" className="text-primary text-sm" />
                                    ) : (
                                        <AppIcon name="gpp_maybe" className="text-[#a1a1aa] text-sm" />
                                    )}
                                </td>
                                <td className="px-4 py-4 text-right relative">
                                    <button
                                        type="button"
                                        aria-label={`Actions for user ${user.username}`}
                                        onClick={() => setOpenUserMenu(openUserMenu === user.id ? null : user.id)}
                                        className="text-[#a1a1aa] hover:text-white transition-colors"
                                    >
                                        <AppIcon name="more_vert" className="text-lg" />
                                    </button>

                                    {openUserMenu === user.id && (
                                        <>
                                            <div className="fixed inset-0 z-40" onClick={() => setOpenUserMenu(null)}></div>
                                            <div className="absolute right-0 top-full mt-1 w-48 bg-[#18181b] border border-[#27272a] rounded shadow-2xl z-50 overflow-hidden">
                                                <button
                                                    type="button"
                                                    onClick={() => {
                                                        setOpenUserMenu(null)
                                                        setResetPwValue('')
                                                        setResetPwUser({ id: user.id, username: user.username })
                                                    }}
                                                    className="w-full px-4 py-3 text-[10px] font-bold uppercase tracking-widest text-left hover:bg-white/[0.05] flex items-center gap-3 transition-colors"
                                                >
                                                    <AppIcon name="password" className="text-sm text-primary" />
                                                    Reset Password
                                                </button>
                                                <button
                                                    type="button"
                                                    disabled={!user.has_2fa}
                                                    onClick={() => {
                                                        setOpenUserMenu(null)
                                                        handleReset2FA(user.id, user.username)
                                                    }}
                                                    className="w-full px-4 py-3 text-[10px] font-bold uppercase tracking-widest text-left hover:bg-white/[0.05] flex items-center gap-3 transition-colors disabled:opacity-30 disabled:cursor-not-allowed"
                                                >
                                                    <AppIcon name="lock_reset" className="text-sm text-warning" />
                                                    Reset 2FA
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => {
                                                        handleDeleteUser(user.id, user.username)
                                                        setOpenUserMenu(null)
                                                    }}
                                                    disabled={currentUser?.id === user.id}
                                                    className={cn(
                                                        "w-full flex items-center gap-2 px-4 py-2 text-[10px] font-bold uppercase tracking-wider transition-colors text-left",
                                                        currentUser?.id === user.id ? "text-muted-foreground opacity-50 cursor-not-allowed" : "text-destructive-text hover:bg-destructive/10"
                                                    )}
                                                >
                                                    <AppIcon name="delete" className="text-sm" />
                                                    Delete User {currentUser?.id === user.id && "(Self)"}
                                                </button>
                                            </div>
                                        </>
                                    )}
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>

            {currentUser?.role === 'admin' && (
                <div className="space-y-4 pt-4" data-testid="api-keys-section">
                    <div className="flex items-center justify-between">
                        <div>
                            <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Scoped API Keys</h3>
                            <p className="text-[10px] text-[#a1a1aa] mt-0.5">
                                Role-scoped, expirable, revocable keys stored as SHA-256 hashes. Interactive admin session required.
                            </p>
                        </div>
                        <button
                            type="button"
                            onClick={() => {
                                setRevealedKey(null)
                                setCreateKeyOpen(true)
                            }}
                            className="px-4 py-2 bg-[#18181b] border border-[#27272a] hover:border-primary/50 text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center gap-2"
                        >
                            <AppIcon name="key" className="text-sm text-primary" />
                            Create API Key
                        </button>
                    </div>

                    <div className="bg-[#121214] border border-[#27272a] rounded overflow-x-auto">
                        <table className="w-full text-left text-xs">
                            <thead className="bg-[#18181b] text-[9px] font-bold uppercase tracking-widest text-[#a1a1aa] border-b border-[#27272a]">
                                <tr>
                                    <th className="px-4 py-3">Name</th>
                                    <th className="px-4 py-3">Prefix</th>
                                    <th className="px-4 py-3">Role</th>
                                    <th className="px-4 py-3">Expires</th>
                                    <th className="px-4 py-3">Status</th>
                                    <th className="px-4 py-3 text-right">Action</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-[#27272a]">
                                {apiKeys.length === 0 ? (
                                    <tr>
                                        <td colSpan={6} className="px-4 py-4 text-[#a1a1aa]">No scoped API keys created.</td>
                                    </tr>
                                ) : (
                                    apiKeys.map((k) => {
                                        const revoked = Boolean(k.revoked_at)
                                        const expired = !revoked && k.expires_at ? new Date(k.expires_at).getTime() <= Date.now() : false
                                        return (
                                            <tr key={k.id}>
                                                <td className="px-4 py-3 text-white">{k.name}</td>
                                                <td className="px-4 py-3 font-mono text-[#a1a1aa]">fsk_{k.key_prefix}_…</td>
                                                <td className="px-4 py-3 uppercase text-[10px] tracking-wider text-[#a1a1aa]">{k.role}</td>
                                                <td className="px-4 py-3 font-mono text-[10px] text-[#a1a1aa]">{k.expires_at ? k.expires_at.slice(0, 10) : 'Never'}</td>
                                                <td className="px-4 py-3 text-[10px] font-bold uppercase">
                                                    {revoked ? (
                                                        <span className="text-red-400">Revoked</span>
                                                    ) : expired ? (
                                                        <span className="text-amber-400">Expired</span>
                                                    ) : (
                                                        <span className="text-primary">Active</span>
                                                    )}
                                                </td>
                                                <td className="px-4 py-3 text-right">
                                                    {!revoked && (
                                                        <button
                                                            type="button"
                                                            onClick={() => handleRevokeApiKey(k)}
                                                            className="px-2.5 py-1 rounded bg-destructive/15 border border-destructive/40 text-destructive-text text-[10px] font-bold uppercase tracking-wider"
                                                        >
                                                            Revoke
                                                        </button>
                                                    )}
                                                </td>
                                            </tr>
                                        )
                                    })
                                )}
                            </tbody>
                        </table>
                    </div>
                </div>
            )}

            <Modal
                isOpen={resetPwUser !== null}
                onClose={() => setResetPwUser(null)}
                titleId="admin-reset-pw-title"
                panelClassName="w-full max-w-md bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden"
            >
                <form onSubmit={handleAdminResetPassword} className="p-6 space-y-4">
                    <h3 id="admin-reset-pw-title" className="text-sm font-bold text-white uppercase tracking-wider">
                        Reset Password: {resetPwUser?.username}
                    </h3>
                    <p className="text-xs text-[#a1a1aa]">
                        This immediately invalidates all active sessions for this user.
                    </p>
                    <input
                        type="password"
                        aria-label="New password"
                        placeholder="New password"
                        value={resetPwValue}
                        onChange={(e) => setResetPwValue(e.target.value)}
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                    />
                    <div className="flex justify-end gap-3">
                        <button type="button" onClick={() => setResetPwUser(null)} className="px-4 py-2 text-[10px] font-bold uppercase text-[#a1a1aa] hover:text-white">
                            Cancel
                        </button>
                        <button type="submit" disabled={!resetPwValue || resetPwSaving} className="px-4 py-2 rounded bg-primary text-black text-[10px] font-bold uppercase tracking-widest disabled:opacity-50">
                            {resetPwSaving ? 'Resetting...' : 'Reset Password'}
                        </button>
                    </div>
                </form>
            </Modal>

            <Modal
                isOpen={createKeyOpen}
                onClose={() => {
                    setCreateKeyOpen(false)
                    setRevealedKey(null)
                }}
                titleId="create-api-key-title"
                panelClassName="w-full max-w-md bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden"
            >
                <div className="p-6 space-y-4">
                    <h3 id="create-api-key-title" className="text-sm font-bold text-white uppercase tracking-wider">
                        Create Scoped API Key
                    </h3>
                    {revealedKey ? (
                        <div className="space-y-3">
                            <div className="p-3 rounded bg-amber-500/10 border border-amber-500/40 text-amber-200 text-xs">
                                Copy this API key now. It will not be shown again.
                            </div>
                            <code className="block p-3 rounded bg-black/50 border border-[#27272a] text-xs font-mono text-primary break-all">
                                {revealedKey}
                            </code>
                            <div className="flex justify-end gap-2">
                                <button
                                    type="button"
                                    onClick={async () => {
                                        try {
                                            await navigator.clipboard.writeText(revealedKey)
                                            showToast('API key copied', 'success')
                                        } catch {
                                            showToast('Copy failed; copy manually', 'warning')
                                        }
                                    }}
                                    className="px-4 py-2 rounded bg-[#18181b] border border-[#27272a] text-white text-[10px] font-bold uppercase tracking-widest"
                                >
                                    Copy Key
                                </button>
                                <button
                                    type="button"
                                    onClick={() => {
                                        setCreateKeyOpen(false)
                                        setRevealedKey(null)
                                    }}
                                    className="px-4 py-2 rounded bg-primary text-black text-[10px] font-bold uppercase tracking-widest"
                                >
                                    Done
                                </button>
                            </div>
                        </div>
                    ) : (
                        <form onSubmit={handleCreateApiKey} className="space-y-3">
                            <input
                                type="text"
                                aria-label="API key name"
                                placeholder="Key name (e.g. monitoring-scraper)"
                                maxLength={64}
                                value={newKeyName}
                                onChange={(e) => setNewKeyName(e.target.value)}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                            />
                            <select
                                aria-label="API key role"
                                value={newKeyRole}
                                onChange={(e) => setNewKeyRole(e.target.value as 'admin' | 'operator' | 'viewer')}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                            >
                                <option value="viewer">Viewer (read-only)</option>
                                <option value="operator">Operator</option>
                                <option value="admin">Admin</option>
                            </select>
                            <input
                                type="number"
                                aria-label="Expires in days"
                                placeholder="Expires in days (blank = never)"
                                min={1}
                                max={3650}
                                value={newKeyExpiry}
                                onChange={(e) => setNewKeyExpiry(e.target.value)}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                            />
                            <div className="flex justify-end gap-3 pt-1">
                                <button type="button" onClick={() => setCreateKeyOpen(false)} className="px-4 py-2 text-[10px] font-bold uppercase text-[#a1a1aa] hover:text-white">
                                    Cancel
                                </button>
                                <button type="submit" disabled={!newKeyName.trim() || creatingKey} className="px-4 py-2 rounded bg-primary text-black text-[10px] font-bold uppercase tracking-widest disabled:opacity-50">
                                    {creatingKey ? 'Creating...' : 'Create Key'}
                                </button>
                            </div>
                        </form>
                    )}
                </div>
            </Modal>
        </div>
    )
}
