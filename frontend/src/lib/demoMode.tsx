import { useState, ReactNode } from 'react'
import { DemoModeContext, MOCK_DRIVES, MOCK_JOBS, MOCK_STATS, MOCK_TAPES } from './demoModeData'

export function DemoModeProvider({ children }: { children: ReactNode }) {
    const [isDemoMode, setIsDemoMode] = useState(() => {
        return localStorage.getItem('demoMode') === 'true'
    })

    const toggleDemoMode = () => {
        const newValue = !isDemoMode
        setIsDemoMode(newValue)
        localStorage.setItem('demoMode', String(newValue))
    }

    return (
        <DemoModeContext.Provider value={{
            isDemoMode,
            toggleDemoMode,
            mockStats: MOCK_STATS,
            mockDrives: MOCK_DRIVES,
            mockTapes: MOCK_TAPES,
            mockJobs: MOCK_JOBS
        }}>
            {children}
        </DemoModeContext.Provider>
    )
}
