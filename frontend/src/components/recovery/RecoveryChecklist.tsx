import { useState, useEffect } from 'react'
import { api } from '@/lib/api'
import { formatLocalTimestamp } from '@/lib/format'
import { isEligibleDataTape, isPlaceholderTape } from '@/lib/media'
import { cn } from '@/lib/utils'
import { AppIcon } from '@/components/ui/AppIcon'

interface ChecklistStep {
    id: string
    title: string
    description: string
    status: 'pending' | 'running' | 'success' | 'warning' | 'error'
    detail?: string
    checkedAt?: string
    error?: string
    autoRun?: boolean
}

interface RecoveryChecklistProps {
    onComplete?: () => void
}

export default function RecoveryChecklist({ onComplete }: RecoveryChecklistProps) {
    const [steps, setSteps] = useState<ChecklistStep[]>([
        {
            id: 'inventory',
            title: 'Library Inventory Check',
            description: 'Inspect cataloged data cartridges and cleaning media state',
            status: 'pending',
            autoRun: true,
        },
        {
            id: 'database',
            title: 'Diagnostics Health Check',
            description: 'Run live backend diagnostics for catalog DB, library, load, and disk',
            status: 'pending',
            autoRun: true,
        },
        {
            id: 'drive',
            title: 'Drive Readiness & Health Telemetry',
            description: 'Check drive operational status, cleaning requests, and 30-day alert score',
            status: 'pending',
            autoRun: true,
        },
        {
            id: 'hardware',
            title: 'Physical Library Bus Scan',
            description: 'Manual fast SCSI/changer scan to confirm physical cartridge visibility',
            status: 'pending',
            autoRun: false,
        },
    ])

    const [checkedSummary, setCheckedSummary] = useState<'none' | 'ready' | 'caution' | 'auto_ok'>('none')

    const evaluateOverall = (updatedSteps: ChecklistStep[]) => {
        const autoSteps = updatedSteps.filter((s) => s.autoRun)
        const autoFinished = autoSteps.every((s) => s.status !== 'pending' && s.status !== 'running')
        if (!autoFinished) {
            setCheckedSummary('none')
            return
        }
        const hasIssue = updatedSteps.some((s) => s.status === 'error' || s.status === 'warning')
        if (hasIssue) {
            setCheckedSummary('caution')
            return
        }
        const allRan = updatedSteps.every((s) => s.status !== 'pending' && s.status !== 'running')
        if (allRan) {
            setCheckedSummary('ready')
            onComplete?.()
            return
        }
        setCheckedSummary('auto_ok')
    }

    useEffect(() => {
        let cancelled = false
        const runAutoChecks = async () => {
            const autoIndices = steps
                .map((s, idx) => (s.autoRun ? idx : -1))
                .filter((idx) => idx >= 0)
            for (const idx of autoIndices) {
                if (cancelled) break
                await runStep(idx)
            }
        }
        void runAutoChecks()
        return () => {
            cancelled = true
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [])

    const runStep = async (index: number) => {
        const stepId = steps[index]?.id
        if (!stepId) return

        setSteps((prev) =>
            prev.map((s, i) => (i === index ? { ...s, status: 'running' as const, error: undefined } : s))
        )

        try {
            let status: ChecklistStep['status'] = 'success'
            let detail = ''
            let checkedAt = new Date().toISOString()

            switch (stepId) {
                case 'inventory': {
                    const tapeRes = await api.getTapes()
                    if (!tapeRes.success || !tapeRes.data) {
                        throw new Error(tapeRes.error || 'Failed to read tape inventory')
                    }
                    const dataTapes = (tapeRes.data.tapes || []).filter((t) => isEligibleDataTape(t, 'recovery'))
                    detail = `${dataTapes.length} eligible data cartridge${dataTapes.length === 1 ? '' : 's'} indexed`
                    if (dataTapes.length === 0) {
                        status = 'warning'
                        detail = 'No eligible data cartridges available in inventory'
                    }
                    break
                }

                case 'database': {
                    const diagRes = await api.getDiagnosticsHealth()
                    if (!diagRes.success || !diagRes.data) {
                        throw new Error(diagRes.error || 'Diagnostics health check unavailable')
                    }
                    const checks: Array<{ name: string; status: string; message?: string }> = diagRes.data.checks || []
                    if (diagRes.data.timestamp) {
                        checkedAt = diagRes.data.timestamp
                    }
                    if (checks.length === 0) {
                        status = 'warning'
                        detail = 'No diagnostic check results returned'
                    } else if (diagRes.data.overall === 'fail' || checks.some((c) => c.status === 'fail')) {
                        const failed = checks.filter((c) => c.status === 'fail').map((c) => `${c.name}: ${c.message || 'failed'}`)
                        throw new Error(failed.join('; ') || 'Health check failed')
                    } else if (diagRes.data.overall === 'warning' || checks.some((c) => c.status === 'warning')) {
                        status = 'warning'
                        detail = checks
                            .filter((c) => c.status === 'warning')
                            .map((c) => `${c.name}: ${c.message}`)
                            .join(' · ')
                    } else {
                        detail = checks.map((c) => `${c.name}: ${c.message || 'pass'}`).join(' · ')
                    }
                    break
                }

                case 'drive': {
                    const [driveRes, predRes] = await Promise.all([
                        api.getDriveHealth(),
                        api.getPredictiveDriveHealth(),
                    ])
                    if (!driveRes.success || !driveRes.data) {
                        throw new Error(driveRes.error || 'Drive readiness query failed')
                    }
                    const drives = driveRes.data.drives || []
                    if (drives.length === 0) {
                        status = 'warning'
                        detail = 'No tape drives reported by controller'
                        break
                    }
                    const predRaw = predRes.data as unknown as { data?: Record<string, { score?: number; status?: string; alert_stats?: { total?: number; critical?: number; warning?: number } }> } | Record<string, { score?: number; status?: string; alert_stats?: { total?: number; critical?: number; warning?: number } }> | undefined
                    const predMap = predRes.success
                        ? ((predRaw && 'data' in predRaw && predRaw.data ? predRaw.data : predRaw) as Record<string, { score?: number; status?: string; alert_stats?: { total?: number; critical?: number; warning?: number } }>)
                        : {}
                    const findings: string[] = []
                    for (let idx = 0; idx < drives.length; idx++) {
                        const d = drives[idx]
                        const key = String(d.id ?? idx)
                        const pred = predMap[key] || predMap[String(idx)]
                        const parts = [`Drive ${key}: ${d.status}`]
                        if (d.cleaning_needed) {
                            status = 'warning'
                            parts.push('cleaning requested')
                        }
                        if (d.status === 'error' || d.status === 'offline') {
                            status = 'error'
                        }
                        if (pred && typeof pred.score === 'number') {
                            const alertTotal = pred.alert_stats?.total ?? 0
                            const critCount = pred.alert_stats?.critical ?? 0
                            const warnCount = pred.alert_stats?.warning ?? 0
                            parts.push(
                                `30d health ${pred.score}% (${pred.status}${alertTotal ? `, ${critCount} critical / ${warnCount} warning` : ', 0 alerts'})`
                            )
                            if (pred.status === 'critical' || pred.status === 'degraded') {
                                if (status !== 'error') status = 'warning'
                            }
                        } else {
                            parts.push('predictive telemetry unavailable')
                        }
                        findings.push(parts.join(' · '))
                    }
                    detail = findings.join(' | ')
                    if (status === 'error') {
                        throw new Error(detail)
                    }
                    break
                }

                case 'hardware': {
                    const hwRes = await api.scanLibrary('fast')
                    if (!hwRes.success) {
                        throw new Error(hwRes.error || 'Hardware library scan failed')
                    }
                    detail = hwRes.data?.tapes
                        ? `SCSI changer scan succeeded (${hwRes.data.tapes.filter((t) => !isPlaceholderTape(t)).length} cartridges detected)`
                        : 'SCSI changer scan succeeded'
                    break
                }
            }

            setSteps((prev) => {
                const updated = prev.map((s, i) =>
                    i === index ? { ...s, status, detail, checkedAt, error: undefined } : s
                )
                evaluateOverall(updated)
                return updated
            })
        } catch (err) {
            const message = err instanceof Error ? err.message : 'Check failed'
            setSteps((prev) => {
                const updated = prev.map((s, i) =>
                    i === index
                        ? {
                              ...s,
                              status: 'error' as const,
                              error: message,
                              checkedAt: new Date().toISOString(),
                          }
                        : s
                )
                evaluateOverall(updated)
                return updated
            })
        }
    }

    return (
        <div className="bg-[#121214] border border-[#27272a] rounded-lg p-6">
            <div className="flex items-center justify-between gap-4 mb-6 flex-wrap">
                <div className="flex items-center gap-3">
                    <div className="size-10 rounded-lg bg-primary/10 flex items-center justify-center">
                        <AppIcon name="checklist" className="text-xl text-primary" />
                    </div>
                    <div>
                        <div className="flex items-center gap-2">
                            <h3 className="text-sm font-bold text-white uppercase tracking-wider">Recovery Readiness Checklist</h3>
                            <span className="px-1.5 py-0.5 rounded-full bg-primary/10 border border-primary/20 text-primary text-[8px] font-bold uppercase tracking-widest">Live Telemetry</span>
                        </div>
                        <p className="text-[11px] text-[#a1a1aa] mt-0.5">Live diagnostics and predictive drive state; physical library scan runs only on demand</p>
                    </div>
                </div>
            </div>

            <div className="space-y-3">
                {steps.map((step, index) => (
                    <div
                        key={step.id}
                        className={cn(
                            'p-4 rounded border transition-all',
                            step.status === 'pending' && 'bg-black/20 border-[#27272a]',
                            step.status === 'running' && 'bg-primary/5 border-primary/30',
                            step.status === 'success' && 'bg-primary/5 border-primary/30',
                            step.status === 'warning' && 'bg-amber-500/5 border-amber-500/30',
                            step.status === 'error' && 'bg-destructive/5 border-destructive/30'
                        )}
                    >
                        <div className="flex items-start gap-3">
                            <div
                                className={cn(
                                    'size-6 rounded-full flex items-center justify-center flex-shrink-0 mt-0.5',
                                    step.status === 'pending' && 'bg-[#27272a]',
                                    step.status === 'running' && 'bg-primary/20',
                                    step.status === 'success' && 'bg-primary/20',
                                    step.status === 'warning' && 'bg-amber-500/20',
                                    step.status === 'error' && 'bg-destructive/20'
                                )}
                            >
                                {step.status === 'pending' && (
                                    <AppIcon name="radio_button_unchecked" className="text-sm text-[#a1a1aa]" />
                                )}
                                {step.status === 'running' && (
                                    <AppIcon name="sync" className="text-sm text-primary animate-spin" />
                                )}
                                {step.status === 'success' && (
                                    <AppIcon name="check_circle" className="text-sm text-primary" />
                                )}
                                {step.status === 'warning' && (
                                    <AppIcon name="warning" className="text-sm text-amber-400" />
                                )}
                                {step.status === 'error' && (
                                    <AppIcon name="error" className="text-sm text-destructive-text" />
                                )}
                            </div>

                            <div className="flex-1 min-w-0">
                                <div className="flex items-center justify-between gap-2 flex-wrap">
                                    <h4
                                        className={cn(
                                            'text-xs font-bold uppercase tracking-wider',
                                            step.status === 'pending' && 'text-[#a1a1aa]',
                                            (step.status === 'running' || step.status === 'success') && 'text-white',
                                            step.status === 'warning' && 'text-amber-300',
                                            step.status === 'error' && 'text-destructive-text'
                                        )}
                                    >
                                        {step.title}
                                    </h4>

                                    <div className="flex items-center gap-2">
                                        {step.checkedAt && (
                                            <span className="text-[10px] font-mono text-[#a1a1aa]">
                                                {formatLocalTimestamp(step.checkedAt)}
                                            </span>
                                        )}
                                        {step.status === 'pending' && !step.autoRun && (
                                            <button
                                                type="button"
                                                onClick={() => void runStep(index)}
                                                className="px-2.5 py-1 rounded bg-primary/10 border border-primary/20 text-primary text-[10px] font-bold uppercase tracking-wider hover:bg-primary/20 transition-all"
                                            >
                                                Run Check
                                            </button>
                                        )}
                                        {(step.status === 'error' || step.status === 'warning') && (
                                            <button
                                                type="button"
                                                onClick={() => void runStep(index)}
                                                className="px-2.5 py-1 rounded bg-white/5 border border-white/15 text-white text-[10px] font-bold uppercase tracking-wider hover:bg-white/10 transition-all"
                                            >
                                                Re-check
                                            </button>
                                        )}
                                    </div>
                                </div>

                                <p className="text-[11px] text-[#a1a1aa] mt-1 leading-relaxed">
                                    {step.detail || (step.status === 'pending' ? `${step.description} (Not yet run)` : step.description)}
                                </p>

                                {step.error && (
                                    <div className="mt-2 p-2 rounded bg-destructive/10 border border-destructive/20">
                                        <p className="text-[10px] text-destructive-text font-mono">{step.error}</p>
                                    </div>
                                )}
                            </div>
                        </div>
                    </div>
                ))}
            </div>

            {checkedSummary === 'ready' && (
                <div className="mt-6 p-4 rounded bg-primary/10 border border-primary/30 flex items-center gap-3">
                    <AppIcon name="verified" className="text-primary text-lg" />
                    <div>
                        <p className="text-xs font-bold text-white uppercase tracking-wider">System Ready for Recovery</p>
                        <p className="text-[11px] text-[#a1a1aa] mt-0.5">All live and physical checks passed without warnings.</p>
                    </div>
                </div>
            )}

            {checkedSummary === 'auto_ok' && (
                <div className="mt-6 p-4 rounded bg-primary/5 border border-primary/20 flex items-center gap-3">
                    <AppIcon name="info" className="text-primary text-lg" />
                    <div>
                        <p className="text-xs font-bold text-white uppercase tracking-wider">Automated Checks Passed — Manual Scan Pending</p>
                        <p className="text-[11px] text-[#a1a1aa] mt-0.5">Run the optional physical library bus scan above to confirm live cartridge visibility.</p>
                    </div>
                </div>
            )}

            {checkedSummary === 'caution' && (
                <div className="mt-6 p-4 rounded bg-amber-500/10 border border-amber-500/30 flex items-center gap-3">
                    <AppIcon name="warning" className="text-amber-400 text-lg" />
                    <div>
                        <p className="text-xs font-bold text-amber-200 uppercase tracking-wider">Proceed With Caution</p>
                        <p className="text-[11px] text-amber-200/80 mt-0.5">
                            One or more readiness checks reported warnings or errors. Review telemetry above before starting physical media operations.
                        </p>
                    </div>
                </div>
            )}
        </div>
    )
}
