import { createContext, useContext, useState, useEffect, ReactNode } from 'react'

interface User {
    id: number
    username: string
    role: string
    has_2fa: boolean
}

interface AuthContextType {
    user: User | null
    token: string | null
    isAuthenticated: boolean
    isLoading: boolean
    login: (token: string, user: User) => void
    logout: () => void
    checkAuth: () => Promise<boolean>
}

const AuthContext = createContext<AuthContextType | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
    const [user, setUser] = useState<User | null>(null)
    const [token, setToken] = useState<string | null>(() => localStorage.getItem('token'))
    const [isLoading, setIsLoading] = useState(true)

    const checkAuth = async (): Promise<boolean> => {
        let storedToken = localStorage.getItem('token')
        if (!storedToken) {
            const cookieMatch = document.cookie.match(/(?:^|;\s*)sso_token=([^;]+)/)
            if (cookieMatch?.[1]) {
                storedToken = decodeURIComponent(cookieMatch[1])
                localStorage.setItem('token', storedToken)
                document.cookie = 'sso_token=; Max-Age=0; path=/; SameSite=Lax'
            }
        }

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
                return true
            }
        } catch (e) {
            console.error("Auth check failed (network/parsing error):", e)
        }

        setIsLoading(false)
        return false
    }

    const login = (newToken: string, newUser: User) => {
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
        checkAuth()
        const onUnauthorized = () => {
            localStorage.removeItem('token')
            setToken(null)
            setUser(null)
        }
        window.addEventListener('fossilsafe:unauthorized', onUnauthorized)
        return () => window.removeEventListener('fossilsafe:unauthorized', onUnauthorized)
    }, [])

    return (
        <AuthContext.Provider value={{
            user,
            token,
            isAuthenticated: !!user,
            isLoading,
            login,
            logout,
            checkAuth
        }}>
            {children}
        </AuthContext.Provider>
    )
}

export function useAuth() {
    const context = useContext(AuthContext)
    if (!context) {
        throw new Error('useAuth must be used within an AuthProvider')
    }
    return context
}
