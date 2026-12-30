import { useState, useEffect } from "react"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"
import { AppIcon } from "@/components/ui/AppIcon"

interface LoginPageProps {
    onLogin: (token: string, username: string, role: string) => void
}

export default function LoginPage({ onLogin }: LoginPageProps) {
    const [username, setUsername] = useState('')
    const [password, setPassword] = useState('')
    const [totpCode, setTotpCode] = useState('')
    const [error, setError] = useState('')
    const [isLoading, setIsLoading] = useState(false)
    const [requires2FA, setRequires2FA] = useState(false)
    const [ssoEnabled, setSsoEnabled] = useState(false)

    useEffect(() => {
        api.getSSOConfig().then(res => {
            if (res.success && res.data?.enabled) {
                setSsoEnabled(true)
            }
        })
        if (typeof window !== 'undefined' && window.location?.search) {
            const params = new URLSearchParams(window.location.search)
            const ssoErr = params.get('error')
            if (ssoErr) {
                const details = params.get('details')
                setError(details ? `SSO sign-in failed (${ssoErr}): ${details}` : `SSO sign-in failed (${ssoErr})`)
            }
        }
    }, [])

    const handleSubmit = async (e: React.FormEvent) => {
        e.preventDefault()

        if (!username || !password) {
            setError('Username and password are required')
            return
        }

        setIsLoading(true)
        setError('')

        try {
            // Fetch CSRF token first
            const csrfRes = await fetch('/api/csrf-token', { credentials: 'include' })
            let csrfToken: string | null = null;
            try {
                const contentType = csrfRes.headers.get("content-type") || "";
                if (contentType.includes("application/json")) {
                    const csrfData = await csrfRes.json();
                    csrfToken = csrfData.data?.csrf_token || csrfData.csrf_token || null;
                }
            } catch {
                console.warn('Could not parse CSRF token, backend might be starting up');
            }

            const res = await fetch('/api/auth/login', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    ...(csrfToken && { 'X-CSRFToken': csrfToken })
                },
                credentials: 'include',
                body: JSON.stringify({
                    username,
                    password,
                    totp_code: totpCode || undefined
                })
            })
            
            let data: {
                success?: boolean;
                error?: string | { message?: string };
                require_2fa?: boolean;
                token?: string;
                data?: { token?: string; user?: { id: number; username: string; role: string; has_2fa: boolean } };
                user?: { id: number; username: string; role: string; has_2fa: boolean };
            };
            const contentType = res.headers.get("content-type") || "";
            if (contentType.includes("application/json")) {
                try {
                    data = await res.json();
                } catch {
                    data = { success: false, error: "FossilSafe backend is starting up or temporarily unavailable. This can take 15-30 seconds during boot. Please wait..." };
                }
            } else {
                const text = await res.text();
                if (res.status === 502 || res.status === 503 || res.status === 504 || text.includes("<html")) {
                    data = { success: false, error: "FossilSafe backend is starting up or temporarily unavailable. This can take 15-30 seconds during boot. Please wait..." };
                } else if (res.status === 404) {
                    data = { success: false, error: "API endpoint not found." };
                } else {
                    data = { success: false, error: `Unexpected response status: ${res.status}` };
                }
            }

            if (data.require_2fa) {
                setRequires2FA(true)
                setError('')
                setIsLoading(false)
                return
            }

            if (!res.ok || !data.success) {
                const errText = typeof data.error === 'string' ? data.error : data.error?.message;
                throw new Error(errText || 'Login failed');
            }

            const payload = (data.data || data) as {
                token?: string;
                username?: string;
                role?: string;
                user?: { id: number; username: string; role: string; has_2fa: boolean };
            };
            const token = payload.token || data.token || '';
            const userObj = payload.user || data.user;
            const uname = userObj?.username || payload.username || username;
            const role = userObj?.role || payload.role || 'operator';
            if (token) {
                localStorage.setItem('token', token);
            }
            onLogin(token, uname, role);
        } catch (err: unknown) {
            console.error('Login error:', err);
            setError(err instanceof Error ? err.message : 'Login failed')
        } finally {
            setIsLoading(false)
        }
    }

    return (
        <div className="min-h-screen bg-[#09090b] flex items-center justify-center p-8">
            <div className="w-full max-w-md">
                {/* Logo */}
                <div className="flex justify-center mb-8">
                    <div className="size-20 flex items-center justify-center rounded-lg bg-primary/10 border border-primary/20 shadow-[0_0_30px_rgba(25,230,100,0.15)] overflow-hidden">
                        <img src="/fossilsafe-logo.svg" alt="FossilSafe" className="size-20 object-contain" />
                    </div>
                </div>

                {/* Card */}
                <div className="bg-[#121214] border border-[#27272a] rounded-lg overflow-hidden shadow-2xl p-8">
                    <div className="text-center mb-6">
                        <h1 className="text-xl font-bold text-white uppercase tracking-tight">FossilSafe</h1>
                        <p className="text-xs text-[#a1a1aa] mt-1">Open-Source LTO Backup System</p>
                    </div>

                    {error && (
                        <div role="alert" className="mb-4 p-3 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs font-medium">
                            {error}
                        </div>
                    )}

                    <form onSubmit={handleSubmit} className="space-y-4">
                        <div className="space-y-2">
                            <label htmlFor="login-username" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Username</label>
                            <input
                                id="login-username"
                                name="username"
                                type="text"
                                value={username}
                                onChange={(e) => setUsername(e.target.value)}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all"
                                placeholder="Enter username"
                                autoComplete="username"
                            />
                        </div>
                        <div className="space-y-2">
                            <label htmlFor="login-password" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Password</label>
                            <input
                                id="login-password"
                                name="password"
                                type="password"
                                value={password}
                                onChange={(e) => setPassword(e.target.value)}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all"
                                placeholder="Enter password"
                                autoComplete="current-password"
                            />
                        </div>

                        {requires2FA && (
                            <div className="space-y-2">
                                <label htmlFor="login-totp" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">
                                    2FA or Recovery Code
                                </label>
                                <input
                                    id="login-totp"
                                    name="totp_code"
                                    type="text"
                                    value={totpCode}
                                    onChange={(e) => setTotpCode(e.target.value.toUpperCase().replace(/[^A-Z0-9-]/g, '').slice(0, 12))}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all text-center tracking-[0.25em]"
                                    placeholder="000000 or XXXXX-XXXXX"
                                    maxLength={12}
                                    autoFocus
                                />
                                <p className="text-[10px] text-[#71717a] px-1">
                                    Enter your 6-digit authenticator code or a single-use recovery code.
                                </p>
                            </div>
                        )}

                        <button
                            type="submit"
                            disabled={isLoading}
                            className={cn(
                                "w-full py-3 bg-primary hover:bg-green-400 text-black font-bold rounded text-sm uppercase tracking-widest transition-all shadow-[0_4px_12px_rgba(25,230,100,0.2)]",
                                isLoading && "opacity-50 cursor-not-allowed"
                            )}
                        >
                            {isLoading ? 'Authenticating...' : requires2FA ? 'Verify' : 'Login'}
                        </button>
                    </form>

                    {ssoEnabled && (
                        <div className="mt-6 pt-6 border-t border-[#27272a]">
                            <button
                                onClick={() => window.location.href = '/api/auth/sso/login'}
                                className="w-full py-3 bg-[#18181b] border border-[#27272a] text-[#a1a1aa] hover:text-white font-bold rounded text-[10px] uppercase tracking-widest transition-all flex items-center justify-center gap-2"
                            >
                                <AppIcon name="login" className="text-sm" />
                                Login with SSO
                            </button>
                        </div>
                    )}
                </div>

                {/* Footer */}
                <div className="text-center mt-6 text-[10px] font-mono uppercase tracking-widest">
                    <a href="https://fossilsafe.io" target="_blank" rel="noopener noreferrer" className="text-[#a1a1aa] hover:text-primary transition-colors">
                        fossilsafe.io
                    </a>
                </div>
            </div>
        </div>
    )
}
