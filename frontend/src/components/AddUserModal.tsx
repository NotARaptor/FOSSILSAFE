import { useState, useEffect } from "react"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"

interface AddUserModalProps {
    isOpen: boolean
    onClose: () => void
    onSuccess?: () => void
}

type UserRole = 'Administrator' | 'Operator' | 'Read-Only'

const ROLE_CAPABILITIES: Record<UserRole, string[]> = {
    Administrator: [
        'Full user, security, 2FA, and system settings administration',
        'Create, pause, abort, and delete backup, archive, and recovery jobs',
        'Manage library media, cleaning cycles, and mail slot configuration',
    ],
    Operator: [
        'Start, pause, abort, and schedule backup and verify jobs',
        'Perform tape loads, unloads, restores, and self-test runs',
        'Cannot alter appliance users, KMS, SSO, or global system settings',
    ],
    'Read-Only': [
        'Inspect dashboard telemetry, jobs, logs, tape inventory, and backup sets',
        'No write access to jobs, schedules, tapes, or system configuration',
    ],
}

export default function AddUserModal({ isOpen, onClose, onSuccess }: AddUserModalProps) {
    const [username, setUsername] = useState('')
    const [password, setPassword] = useState('')
    const [confirmPassword, setConfirmPassword] = useState('')
    const [role, setRole] = useState<UserRole>('Operator')
    const [showPassword, setShowPassword] = useState(false)
    const [isLoading, setIsLoading] = useState(false)
    const [error, setError] = useState('')

    useEffect(() => {
        if (isOpen) {
            setUsername('')
            setPassword('')
            setConfirmPassword('')
            setRole('Operator')
            setShowPassword(false)
            setError('')
        }
    }, [isOpen])

    const handleCreateUser = async (e: React.FormEvent) => {
        e.preventDefault()
        if (!username.trim() || !password) {
            setError('Username and password are required')
            return
        }
        if (password.length < 8) {
            setError('Password must be at least 8 characters')
            return
        }
        if (password !== confirmPassword) {
            setError('Passwords do not match')
            return
        }

        setIsLoading(true)
        setError('')

        try {
            const roleMap: Record<UserRole, 'admin' | 'operator' | 'viewer'> = {
                Administrator: 'admin',
                Operator: 'operator',
                'Read-Only': 'viewer',
            }

            const res = await api.createUser({
                username: username.trim(),
                password,
                role: roleMap[role] || 'viewer',
            })

            if (res.success) {
                onSuccess?.()
                onClose()
            } else {
                setError(res.error || 'Failed to create user')
            }
        } catch {
            setError('Failed to create user. Network error.')
        } finally {
            setIsLoading(false)
        }
    }

    if (!isOpen) return null

    return (
        <div className="fixed inset-0 z-[100] flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="add-user-modal-title">
            <div className="absolute inset-0 bg-black/80 backdrop-blur-sm" onClick={onClose} />

            <form
                onSubmit={(e) => void handleCreateUser(e)}
                className="relative w-full max-w-2xl bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden flex flex-col md:flex-row"
            >
                <div className="flex-1 p-6 sm:p-8 border-b md:border-b-0 md:border-r border-[#27272a]">
                    <div className="flex items-center gap-3 mb-6">
                        <span className="material-symbols-outlined text-primary">person_add</span>
                        <div>
                            <h2 id="add-user-modal-title" className="text-sm font-bold text-white uppercase tracking-wider">Add New User</h2>
                            <p className="text-[10px] text-[#a1a1aa] font-mono uppercase">Provision system credentials</p>
                        </div>
                    </div>

                    {error && (
                        <div role="alert" className="mb-5 p-3 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs font-mono">
                            {error}
                        </div>
                    )}

                    <div className="space-y-4">
                        <div className="space-y-1.5">
                            <label htmlFor="add-user-username" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">
                                Username
                            </label>
                            <input
                                id="add-user-username"
                                name="new_username"
                                type="text"
                                autoComplete="username"
                                value={username}
                                onChange={(e) => setUsername(e.target.value)}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-2.5 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all"
                                placeholder="j.smith"
                            />
                        </div>

                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                            <div className="space-y-1.5">
                                <label htmlFor="add-user-password" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">
                                    Password
                                </label>
                                <div className="relative">
                                    <input
                                        id="add-user-password"
                                        name="new_password"
                                        type={showPassword ? "text" : "password"}
                                        autoComplete="new-password"
                                        value={password}
                                        onChange={(e) => setPassword(e.target.value)}
                                        className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-2.5 pr-10 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all"
                                    />
                                    <button
                                        type="button"
                                        aria-label={showPassword ? 'Hide password' : 'Show password'}
                                        onClick={() => setShowPassword(!showPassword)}
                                        className="absolute right-3 top-1/2 -translate-y-1/2 text-[#a1a1aa] hover:text-white transition-colors"
                                    >
                                        <span className="material-symbols-outlined text-lg">
                                            {showPassword ? 'visibility_off' : 'visibility'}
                                        </span>
                                    </button>
                                </div>
                            </div>
                            <div className="space-y-1.5">
                                <label htmlFor="add-user-confirm" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">
                                    Confirm Password
                                </label>
                                <input
                                    id="add-user-confirm"
                                    name="confirm_password"
                                    type={showPassword ? "text" : "password"}
                                    autoComplete="new-password"
                                    value={confirmPassword}
                                    onChange={(e) => setConfirmPassword(e.target.value)}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-2.5 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all"
                                />
                            </div>
                        </div>

                        <div className="space-y-1.5">
                            <label htmlFor="add-user-role" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">
                                System Role
                            </label>
                            <select
                                id="add-user-role"
                                value={role}
                                onChange={(e) => setRole(e.target.value as UserRole)}
                                className="w-full bg-[#09090b] border border-[#27272a] rounded px-4 py-2.5 text-xs font-bold text-white focus:border-primary/50 outline-none cursor-pointer uppercase tracking-widest"
                            >
                                <option value="Administrator">Administrator</option>
                                <option value="Operator">Operator</option>
                                <option value="Read-Only">Read-Only</option>
                            </select>
                        </div>
                    </div>
                </div>

                <div className="flex-1 p-6 sm:p-8 bg-[#09090b]/50 flex flex-col justify-between">
                    <div>
                        <h3 className="text-[10px] font-bold text-white uppercase tracking-widest mb-4">Role Capabilities ({role})</h3>
                        <ul className="space-y-2.5 text-xs text-[#a1a1aa]">
                            {ROLE_CAPABILITIES[role].map((cap, idx) => (
                                <li key={idx} className="flex items-start gap-2.5 p-3 rounded border border-[#27272a] bg-black/30">
                                    <span className="material-symbols-outlined text-sm text-primary shrink-0 mt-0.5">check_circle</span>
                                    <span>{cap}</span>
                                </li>
                            ))}
                        </ul>
                    </div>

                    <div className="mt-8 flex items-center justify-end gap-4">
                        <button
                            type="button"
                            onClick={onClose}
                            className="px-4 py-2.5 text-[#a1a1aa] hover:text-white text-[10px] font-bold uppercase tracking-widest transition-colors"
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            disabled={isLoading}
                            className={cn(
                                "px-6 py-2.5 bg-primary hover:bg-green-400 text-black text-[10px] font-bold uppercase tracking-widest rounded transition-all",
                                isLoading && "opacity-50 cursor-not-allowed"
                            )}
                        >
                            {isLoading ? 'Provisioning...' : 'Provision User'}
                        </button>
                    </div>
                </div>
            </form>
        </div>
    )
}
