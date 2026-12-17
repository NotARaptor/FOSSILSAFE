import { CheckCircle2, AlertTriangle, XCircle, Info } from 'lucide-react'
import { cn } from '@/lib/utils'
import { formatLocalTimestamp, getDisplayTimeZone } from '@/lib/format'

export interface NormalizedHealthCheck {
    name: string
    status: 'pass' | 'warning' | 'fail' | 'unknown'
    message: string
}

interface RawHealthCheck {
    name?: unknown
    status?: unknown
    message?: unknown
}

function normalizeHealthChecks(checks: unknown): NormalizedHealthCheck[] {
    if (Array.isArray(checks)) {
        return checks.map((c, idx) => {
            const item = (c && typeof c === 'object' ? c : {}) as RawHealthCheck
            return {
                name: String(item.name || `Check ${idx + 1}`),
                status: mapStatus(item.status),
                message: String(item.message || item.status || 'Unknown'),
            }
        })
    }
    if (checks && typeof checks === 'object') {
        return Object.entries(checks as Record<string, unknown>).map(([key, c]) => {
            const item = (c && typeof c === 'object' ? c : {}) as RawHealthCheck
            return {
                name: String(item.name || key.replace(/_/g, ' ')),
                status: mapStatus(item.status),
                message: String(item.message || item.status || 'Unknown'),
            }
        })
    }
    return []
}

function mapStatus(raw: unknown): 'pass' | 'warning' | 'fail' | 'unknown' {
    const s = String(raw || '').toLowerCase()
    if (s === 'pass' || s === 'ok' || s === 'healthy' || s === 'completed' || s === 'success') return 'pass'
    if (s === 'warning' || s === 'degraded') return 'warning'
    if (s === 'fail' || s === 'error' || s === 'critical' || s === 'failed') return 'fail'
    return 'unknown'
}

interface HealthChecksListProps {
    healthData: {
        timestamp?: string
        overall?: string
        checks?: unknown
    } | null
    emptyMessage?: string
}

export default function HealthChecksList({
    healthData,
    emptyMessage = 'No health check data available. Run diagnostics to populate.',
}: HealthChecksListProps) {
    const checks = normalizeHealthChecks(healthData?.checks)

    if (checks.length === 0) {
        return (
            <div className="py-6 text-center text-xs text-[#a1a1aa]">
                {emptyMessage}
            </div>
        )
    }

    return (
        <div className="space-y-2.5">
            {healthData?.timestamp && (
                <div className="flex items-center justify-between text-[10px] font-mono text-[#a1a1aa] pb-1">
                    <span>Checked ({getDisplayTimeZone()})</span>
                    <span>{formatLocalTimestamp(healthData.timestamp)}</span>
                </div>
            )}
            {checks.map((check, idx) => (
                <div
                    key={`${check.name}-${idx}`}
                    className={cn(
                        'flex items-center justify-between gap-3 p-2.5 rounded border bg-black/40 transition-colors',
                        check.status === 'fail'
                            ? 'border-destructive/40'
                            : check.status === 'warning'
                              ? 'border-amber-500/40'
                              : 'border-[#27272a]'
                    )}
                >
                    <div className="flex items-center gap-2.5 min-w-0">
                        {check.status === 'pass' && <CheckCircle2 className="size-4 text-primary shrink-0" />}
                        {check.status === 'warning' && <AlertTriangle className="size-4 text-amber-400 shrink-0" />}
                        {check.status === 'fail' && <XCircle className="size-4 text-destructive-text shrink-0" />}
                        {check.status === 'unknown' && <Info className="size-4 text-[#a1a1aa] shrink-0" />}
                        <div className="min-w-0">
                            <div className="text-[11px] font-bold text-white uppercase tracking-wider truncate">
                                {check.name}
                            </div>
                            <div className="text-[10px] text-[#a1a1aa] truncate" title={check.message}>
                                {check.message}
                            </div>
                        </div>
                    </div>
                    <span
                        className={cn(
                            'text-[9px] font-mono font-bold uppercase px-1.5 py-0.5 rounded shrink-0 border',
                            check.status === 'pass'
                                ? 'bg-primary/10 text-primary border-primary/20'
                                : check.status === 'warning'
                                  ? 'bg-amber-500/10 text-amber-300 border-amber-500/30'
                                  : check.status === 'fail'
                                    ? 'bg-destructive/15 text-destructive-text border-destructive/30'
                                    : 'bg-[#27272a] text-[#a1a1aa] border-[#3f3f46]'
                        )}
                    >
                        {check.status}
                    </span>
                </div>
            ))}
        </div>
    )
}
