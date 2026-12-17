import { createContext, useContext } from 'react'

export interface AuthUser {
    id: number
    username: string
    role: string
    has_2fa: boolean
}

export interface AuthContextType {
    user: AuthUser | null
    token: string | null
    isAuthenticated: boolean
    isLoading: boolean
    login: (token: string, user: AuthUser) => void
    logout: () => void
    checkAuth: () => Promise<boolean>
}

export const AuthContext = createContext<AuthContextType | null>(null)

export function useAuth() {
    const context = useContext(AuthContext)
    if (!context) {
        throw new Error('useAuth must be used within an AuthProvider')
    }
    return context
}
