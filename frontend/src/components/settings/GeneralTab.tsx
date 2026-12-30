import { useState, useEffect, useCallback } from "react"
import { cn } from "@/lib/utils"
import { api, SystemInfo } from "@/lib/api"
import AccountSecurityPanel from "./AccountSecurityPanel"

interface GeneralTabProps {
    isDemoMode: boolean
    toggleDemoMode: () => void
}

export default function GeneralTab({ isDemoMode, toggleDemoMode }: GeneralTabProps) {
    const [systemInfo, setSystemInfo] = useState<Partial<SystemInfo> | null>(null)

    const fetchSystemInfo = useCallback(async () => {
        if (isDemoMode) {
            setSystemInfo({
                version: 'v3.4.1-stable',
                hostname: 'DEMO-NODE',
                uptime: 3600,
                load_avg: [0.1, 0.2, 0.3],
                hardware_available: true,
            })
            return
        }
        try {
            const res = await api.getSystemInfo()
            if (res.success && res.data) {
                setSystemInfo(res.data)
            }
        } catch (err) {
            console.error(err)
        }
    }, [isDemoMode])

    useEffect(() => {
        let cancelled = false
        queueMicrotask(() => {
            if (!cancelled) {
                void fetchSystemInfo()
            }
        })
        return () => {
            cancelled = true
        }
    }, [fetchSystemInfo])

    return (
        <div>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
            <div className="bg-[#121214] border border-[#27272a] rounded p-6">
                <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em] mb-4">Demo Mode</h3>
                <p className="text-[10px] text-[#a1a1aa] mb-6">
                    Enable demo mode to use mock data without requiring backend or hardware connectivity.
                </p>
                <label className="flex items-center gap-4 cursor-pointer group">
                    <div className="relative">
                        <input type="checkbox" className="sr-only peer" checked={isDemoMode} onChange={toggleDemoMode} />
                        <div className="w-11 h-6 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                        <div className="absolute left-1 top-1 bg-white w-4 h-4 rounded-full transition-all peer-checked:left-6"></div>
                    </div>
                    <span className="text-[10px] font-bold text-[#a1a1aa] group-hover:text-white uppercase tracking-widest transition-colors">
                        {isDemoMode ? 'Demo Mode Enabled' : 'Demo Mode Disabled'}
                    </span>
                </label>
                {isDemoMode && (
                    <div className="mt-4 p-3 rounded bg-warning/10 border border-warning/20 text-warning text-[10px]">
                        <strong>Warning:</strong> Demo mode is active. All data is simulated.
                    </div>
                )}
            </div>

            <div className="bg-[#121214] border border-[#27272a] rounded p-6 font-mono">
                <h3 className="font-sans text-xs font-bold text-white uppercase tracking-[0.25em] mb-6">System Information</h3>
                <div className="space-y-4">
                    {[
                        { l: 'Hostname', v: systemInfo?.hostname || 'FS-PROD-01' },
                        { l: 'Backend', v: isDemoMode ? 'Demo Mode' : 'Connected', c: isDemoMode ? 'text-warning' : 'text-primary' },
                        {
                            l: 'Uptime',
                            v: systemInfo?.uptime
                                ? `${Math.floor(systemInfo.uptime / 3600)}h ${Math.floor((systemInfo.uptime % 3600) / 60)} m`
                                : '0h 0m',
                        },
                    ].map((stat, i) => (
                        <div key={i} className="flex justify-between items-center pb-3 border-b border-[#27272a] last:border-0 last:pb-0">
                            <span className="text-[9px] text-[#a1a1aa] uppercase tracking-widest">{stat.l}</span>
                            <span className={cn("text-[10px] font-bold uppercase", stat.c || "text-white/80")}>{stat.v}</span>
                        </div>
                    ))}
                </div>
            </div>
        </div>
        <AccountSecurityPanel isDemoMode={isDemoMode} />
        </div>
    )
}
