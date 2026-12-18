import { useState, useEffect, useCallback, ReactNode } from 'react'
import { AuthContext, AuthUser } from './authStore'
import { api } from '@/lib/api'

export function AuthProvider({ children }: { children: ReactNode }) {
    const [user, setUser] = useState<AuthUser | null>(null)
    const [token, setToken] = useState<string | null>(() =>
        typeof localStorage !== 'undefined' && typeof localStorage.getItem === 'function'
            ? localStorage.getItem('token')
            : null
    )
    const [isLoading, setIsLoading] = useState(true)

    const checkAuth = useCallback(async (): Promise<boolean> => {
        const storedToken = localStorage.getItem('token')

        try {
            const res = await fetch('/api/auth/me', {
                credentials: 'include',
                headers: storedToken ? { 'Authorization': `Bearer ${storedToken}` } : {}
            })

            if (!res.ok) {
                if (res.status === 401) {
                    localStorage.removeItem('token')
                    setToken(null)
                    setUser(null)
                }
                setIsLoading(false)
                return false
            }

            const data = await res.json()
            if (data.success && data.data) {
                setUser(data.data)
                if (storedToken) {
                    setToken(storedToken)
                }
                setIsLoading(false)
                return !data.data.require_2fa
            }
        } catch (e) {
            console.error("Auth check failed (network/parsing error):", e)
        }

        setIsLoading(false)
        return false
    }, [])

    const verify2FA = useCallback(async (code: string): Promise<{ success: boolean; error?: string }> => {
        const trimmed = code.trim()
        if (!trimmed) {
            return { success: false, error: '2FA verification code is required' }
        }
        const res = await api.verify2FA(trimmed)
        if (!res.success) {
            return { success: false, error: res.error || 'Invalid 2FA verification code' }
        }
        await checkAuth()
        return { success: true }
    }, [checkAuth])

    const login = (newToken: string, newUser: AuthUser) => {
        localStorage.setItem('token', newToken)
        setToken(newToken)
        setUser(newUser)
        if (!newUser.id) {
            void checkAuth()
        }
    }

    const logout = async () => {
        try {
            const activeToken = token || localStorage.getItem('token')
            let csrfToken: string | null = null
            try {
                const csrfRes = await fetch('/api/csrf-token', { credentials: 'include' })
                const csrfData = await csrfRes.json()
                csrfToken = csrfData.csrf_token || csrfData.data?.csrf_token || null
            } catch {
                // Proceed with logout request even if CSRF endpoint is unreachable
            }
            await fetch('/api/auth/logout', {
                method: 'POST',
                credentials: 'include',
                headers: {
                    ...(activeToken ? { 'Authorization': `Bearer ${activeToken}` } : {}),
                    ...(csrfToken ? { 'X-CSRFToken': csrfToken } : {})
                }
            })
        } catch {
            // Ignore errors on logout
        }
        localStorage.removeItem('token')
        setToken(null)
        setUser(null)
    }

    useEffect(() => {
        let cancelled = false
        queueMicrotask(() => {
            if (!cancelled) {
                void checkAuth()
            }
        })
        const onUnauthorized = () => {
            localStorage.removeItem('token')
            setToken(null)
            setUser(null)
        }
        window.addEventListener('fossilsafe:unauthorized', onUnauthorized)
        return () => {
            cancelled = true
            window.removeEventListener('fossilsafe:unauthorized', onUnauthorized)
        }
    }, [checkAuth])

    const requires2FA = Boolean(user?.require_2fa)
    const isAuthenticated = Boolean(user) && !requires2FA

    return (
        <AuthContext.Provider value={{
            user,
            token,
            isAuthenticated,
            requires2FA,
            isLoading,
            login,
            logout,
            verify2FA,
            checkAuth
        }}>
            {children}
        </AuthContext.Provider>
    )
}
