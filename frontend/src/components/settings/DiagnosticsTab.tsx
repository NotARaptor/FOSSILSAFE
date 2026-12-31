import { useState, useEffect, useCallback } from "react"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"
import { useToast } from "@/contexts/toastStore"
import DiagnosticsHistory from "@/components/DiagnosticsHistory"
import HealthChecksList from "@/components/diagnostics/HealthChecksList"
import { AppIcon } from "@/components/ui/AppIcon"

interface DiagnosticsHealthSnapshot {
    overall?: string
    timestamp?: string
    checks?: unknown
}

export default function DiagnosticsTab() {
    const { showToast } = useToast()
    const [diagnosticsHealth, setDiagnosticsHealth] = useState<DiagnosticsHealthSnapshot | null>(null)
    const [diagLoading, setDiagLoading] = useState(false)
    const [diagRunning, setDiagRunning] = useState(false)
    const [bundleLoading, setBundleLoading] = useState(false)
    const [bundleResult, setBundleResult] = useState<{ message: string; bundle_path: string } | null>(null)

    const fetchDiagnosticsHealth = useCallback(async () => {
        setDiagLoading(true)
        try {
            const res = await api.getDiagnosticsHealth()
            if (res.success && res.data) {
                setDiagnosticsHealth(res.data)
            }
        } catch (e) {
            console.error(e)
        } finally {
            setDiagLoading(false)
        }
    }, [])

    useEffect(() => {
        void fetchDiagnosticsHealth()
    }, [fetchDiagnosticsHealth])

    const handleRunDiagnostics = async () => {
        if (diagRunning) return
        setDiagRunning(true)
        try {
            const res = await api.runDiagnostics()
            if (res.success) {
                showToast(`Diagnostics job #${res.data?.job_id} started. Track progress in Jobs.`, 'success')
                await fetchDiagnosticsHealth()
            } else {
                showToast(`Failed to start diagnostics: ${res.error || 'Unknown error'}`, 'error')
            }
        } catch (e) {
            showToast(`Failed to run diagnostics: ${e instanceof Error ? e.message : String(e)}`, 'error')
        } finally {
            setDiagRunning(false)
        }
    }

    const handleGenerateBundle = async () => {
        setBundleLoading(true)
        setBundleResult(null)
        try {
            const res = await api.generateSupportBundle()
            if (res.success) {
                setBundleResult(res.data || null)
                showToast('Support bundle generated', 'success')
            } else {
                showToast(`Failed to generate support bundle: ${res.error || 'Unknown error'}`, 'error')
            }
        } catch (e) {
            showToast(`Failed to generate bundle: ${e instanceof Error ? e.message : String(e)}`, 'error')
        } finally {
            setBundleLoading(false)
        }
    }

    return (
        <div className="space-y-8">
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
                <div className="bg-[#121214] border border-[#27272a] rounded p-6">
                    <div className="flex items-center justify-between mb-6">
                        <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">System Health</h3>
                        <button
                            type="button"
                            onClick={fetchDiagnosticsHealth}
                            disabled={diagLoading}
                            className="text-[#a1a1aa] hover:text-white transition-colors"
                        >
                            <AppIcon name="refresh" className={cn("text-sm", diagLoading && "animate-spin")} />
                        </button>
                    </div>

                    {diagLoading && !diagnosticsHealth ? (
                        <div className="py-12 flex flex-col items-center justify-center text-[#a1a1aa]">
                            <div className="w-8 h-8 border-2 border-primary/20 border-t-primary rounded-full animate-spin mb-4"></div>
                            <span className="text-[10px] font-bold uppercase tracking-widest">Polling Health Data...</span>
                        </div>
                    ) : (
                        <HealthChecksList
                            healthData={diagnosticsHealth}
                            emptyMessage="No health check data available. Run diagnostics to populate."
                        />
                    )}
                </div>

                <div className="space-y-8">
                    <div className="bg-[#121214] border border-[#27272a] rounded p-6">
                        <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em] mb-4">Infrastructure Diagnostics</h3>
                        <p className="text-[10px] text-[#a1a1aa] mb-6">
                            Execution of deep hardware probes, tape drive latency tests, and library inventory calibration.
                        </p>
                        <button
                            type="button"
                            disabled={diagRunning}
                            onClick={handleRunDiagnostics}
                            className="w-full py-4 bg-[#18181b] hover:bg-[#27272a] border border-[#27272a] text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center justify-center gap-3 transition-all group disabled:opacity-50"
                        >
                            <AppIcon name="precision_manufacturing" className="text-primary text-lg group-hover:scale-110 transition-transform" />
                            {diagRunning ? 'Starting Probe…' : 'Initialize Deep Hardware Probe'}
                        </button>
                    </div>

                    <div className="bg-[#121214] border border-[#27272a] rounded p-6">
                        <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em] mb-4">Support Bundle</h3>
                        <p className="text-[10px] text-[#a1a1aa] mb-6">
                            Generate a redacted archive containing system metrics, hardware logs, and performance statistics for technical analysis.
                        </p>

                        {!bundleResult ? (
                            <button
                                type="button"
                                onClick={handleGenerateBundle}
                                disabled={bundleLoading}
                                className="w-full py-4 bg-primary text-black font-bold rounded text-[10px] uppercase tracking-[0.3em] flex items-center justify-center gap-3 transition-all hover:bg-green-400 disabled:opacity-50 shadow-[0_4px_20px_rgba(25,230,100,0.1)] active:scale-[0.98]"
                            >
                                {bundleLoading ? (
                                    <>
                                        <div className="size-4 border-2 border-black/20 border-t-black rounded-full animate-spin"></div>
                                        Archiving...
                                    </>
                                ) : (
                                    <>
                                        <AppIcon name="package_2" className="text-lg" />
                                        Collect Support Bundle
                                    </>
                                )}
                            </button>
                        ) : (
                            <div className="space-y-3 animate-in zoom-in-95 duration-300">
                                <div className="p-3 bg-primary/10 border border-primary/20 rounded flex items-center gap-3">
                                    <AppIcon name="check_circle" className="text-primary text-lg" />
                                    <div className="flex-1">
                                        <p className="text-[10px] font-bold text-white uppercase">Bundle Ready</p>
                                        <p className="text-[9px] text-primary/80 font-mono mt-1 truncate">{bundleResult.bundle_path.split('/').pop()}</p>
                                    </div>
                                </div>
                                <div className="grid grid-cols-2 gap-3">
                                    <button
                                        type="button"
                                        onClick={() => api.downloadBlob(`/api/diagnostics/bundle/download?path=${encodeURIComponent(bundleResult.bundle_path)}`, bundleResult.bundle_path.split('/').pop() || 'support-bundle.tar.gz')}
                                        className="py-3 bg-white text-black font-bold rounded text-[9px] uppercase tracking-widest flex items-center justify-center gap-2 hover:bg-[#71717a] transition-all"
                                    >
                                        <AppIcon name="download" className="text-sm" />
                                        Download
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => setBundleResult(null)}
                                        className="py-3 bg-[#18181b] border border-[#27272a] text-[#a1a1aa] font-bold rounded text-[9px] uppercase tracking-widest hover:text-white transition-all"
                                    >
                                        Clear
                                    </button>
                                </div>
                            </div>
                        )}
                    </div>
                </div>
            </div>

            <DiagnosticsHistory />
        </div>
    )
}
