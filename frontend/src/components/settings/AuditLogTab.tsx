import { useState, useEffect, useCallback } from "react"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"
import { getErrorMessage } from "@/lib/errors"
import { formatLocalTimestamp } from "@/lib/format"
import { useToast } from "@/contexts/toastStore"
import { AppIcon } from "@/components/ui/AppIcon"

interface AuditLogEntry {
    id?: number
    created_at?: string
    timestamp?: string
    username: string
    action: string
    detail: string
    details?: string
    message?: string
}

interface AuditVerificationEntry {
    id?: number
    timestamp?: string
    verified_at?: string
    valid: boolean
    total_entries: number
    verified_count?: number
    error_message?: string
}

interface AuditLogTabProps {
    isDemoMode: boolean
}

export default function AuditLogTab({ isDemoMode }: AuditLogTabProps) {
    const { showToast } = useToast()
    const [auditLogs, setAuditLogs] = useState<AuditLogEntry[]>([])
    const [auditLoading, setAuditLoading] = useState(false)
    const [verifyingAudit, setVerifyingAudit] = useState(false)
    const [generatingReport, setGeneratingReport] = useState(false)
    const [verificationResult, setVerificationResult] = useState<{
        valid: boolean
        total_entries: number
        verified?: number
        legacy_entries?: number
        checkpoint_verified?: boolean
        first_invalid_id?: number
        error?: string
    } | null>(null)
    const [auditVerificationHistory, setAuditVerificationHistory] = useState<AuditVerificationEntry[]>([])

    const fetchAuditLogs = useCallback(async () => {
        if (isDemoMode) {
            setAuditLogs([
                { created_at: new Date().toISOString(), username: 'admin', action: 'LOGIN', detail: 'Successful authentication' },
                { created_at: new Date(Date.now() - 100000).toISOString(), username: 'system', action: 'JOB_START', detail: 'Job #1002 started' },
            ])
            return
        }
        setAuditLoading(true)
        const res = await api.getAuditLog(50)
        if (res.success && res.data) {
            setAuditLogs(res.data.entries)
        }
        setAuditLoading(false)
    }, [isDemoMode])

    const fetchAuditVerificationHistory = useCallback(async () => {
        if (isDemoMode) {
            setAuditVerificationHistory([
                { timestamp: new Date().toISOString(), valid: true, total_entries: 150, verified_count: 150 },
            ])
            return
        }
        try {
            const res = await api.getAuditVerificationHistory(10)
            if (res.success && res.data) {
                setAuditVerificationHistory(res.data.history as AuditVerificationEntry[])
            }
        } catch (e) {
            console.error(e)
        }
    }, [isDemoMode])

    useEffect(() => {
        void fetchAuditLogs()
        void fetchAuditVerificationHistory()
    }, [fetchAuditLogs, fetchAuditVerificationHistory])

    const handleGenerateComplianceReport = async () => {
        setGeneratingReport(true)
        try {
            if (isDemoMode) {
                await new Promise(r => setTimeout(r, 2000))
                const mockReport = {
                    report_id: 'RPT-DEMO-' + Math.random().toString(36).substr(2, 6).toUpperCase(),
                    generated_at: new Date().toISOString(),
                    status: 'COMPLIANT',
                    compliance_stats: {
                        worm_locked_tapes: 4,
                        total_audit_entries: 1240,
                        security_events_summary: { login_failures: 12 },
                    },
                    signature: 'OFFLINE_DEMO_SIGNATURE_INVALID_FOR_PRODUCTION',
                }
                const blob = new Blob([JSON.stringify(mockReport, null, 4)], { type: 'application/json' })
                const url = URL.createObjectURL(blob)
                const a = document.createElement('a')
                a.href = url
                a.download = `fossil_safe_compliance_${new Date().toISOString().split('T')[0]}.json`
                a.click()
            } else {
                const res = await api.getComplianceReport()
                if (res.success && res.data) {
                    const blob = new Blob([JSON.stringify(res.data, null, 4)], { type: 'application/json' })
                    const url = URL.createObjectURL(blob)
                    const a = document.createElement('a')
                    a.href = url
                    a.download = `fossil_safe_compliance_${new Date().toISOString().split('T')[0]}.json`
                    a.click()
                    showToast('Compliance report generated and downloaded.', 'success')
                } else {
                    showToast('Failed to generate compliance report: ' + (res.error || 'Unknown error'), 'error')
                }
            }
        } catch (e: unknown) {
            showToast('Error generating report: ' + getErrorMessage(e, 'Unknown error'), 'error')
        } finally {
            setGeneratingReport(false)
        }
    }

    const handleVerifyAudit = async () => {
        setVerifyingAudit(true)
        setVerificationResult(null)
        try {
            if (isDemoMode) {
                await new Promise(r => setTimeout(r, 1500))
                setVerificationResult({ valid: true, total_entries: auditLogs.length, verified: auditLogs.length })
            } else {
                const res = await api.verifyAuditChain()
                if (res.success && res.data) {
                    setVerificationResult(res.data)
                } else {
                    showToast('Verification failed: ' + (res.error || 'Unknown error'), 'error')
                }
            }
        } catch (e: unknown) {
            showToast('Verification error: ' + getErrorMessage(e, 'Unknown error'), 'error')
        } finally {
            setVerifyingAudit(false)
        }
    }

    const handleExportAuditCsv = () => {
        if (auditLogs.length === 0) {
            showToast('No audit entries available to export', 'info')
            return
        }
        const csvEscape = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`
        const rows = [
            ['timestamp', 'username', 'action', 'details'].map(csvEscape).join(','),
            ...auditLogs.map((log) =>
                [
                    log.timestamp || log.created_at || '',
                    log.username || '',
                    log.action || '',
                    log.detail || log.message || '',
                ]
                    .map(csvEscape)
                    .join(',')
            ),
        ]
        const blob = new Blob([rows.join('\n')], { type: 'text/csv;charset=utf-8' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = `fossilsafe-audit-log-${new Date().toISOString().slice(0, 10)}.csv`
        document.body.appendChild(a)
        a.click()
        a.remove()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
        showToast(`Exported ${auditLogs.length} audit entries to CSV`, 'success')
    }

    return (
        <div className="space-y-6">
            <div className="flex items-center justify-between flex-wrap gap-3">
                <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Audit Trail</h3>
                <div className="flex items-center gap-3 flex-wrap">
                    <button
                        type="button"
                        onClick={handleGenerateComplianceReport}
                        disabled={generatingReport}
                        className={cn(
                            "px-4 py-2 bg-primary text-black font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center gap-2 transition-all hover:bg-green-400 shadow-[0_4px_12px_rgba(25,230,100,0.1)]",
                            generatingReport && "opacity-50"
                        )}
                    >
                        <AppIcon name={generatingReport ? 'history_edu' : 'assignment_turned_in'} className={cn("text-sm", generatingReport && "animate-spin")} />
                        {generatingReport ? 'Generating Report...' : 'Compliance Report'}
                    </button>
                    <button
                        type="button"
                        onClick={handleVerifyAudit}
                        disabled={verifyingAudit}
                        className={cn(
                            "px-4 py-2 bg-[#18181b] hover:bg-[#27272a] border border-[#27272a] text-[#a1a1aa] hover:text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center gap-2 transition-all",
                            verifyingAudit && "opacity-50"
                        )}
                    >
                        <AppIcon name={verifyingAudit ? 'sync' : 'verified_user'} className={cn("text-sm", verifyingAudit && "animate-spin")} />
                        {verifyingAudit ? 'Verifying...' : 'Integrity Check'}
                    </button>
                    <button
                        type="button"
                        onClick={handleExportAuditCsv}
                        className="px-4 py-2 bg-[#18181b] hover:bg-[#27272a] border border-[#27272a] text-[#e4e4e7] hover:text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center gap-2"
                    >
                        <AppIcon name="download" className="text-sm" />
                        Export CSV
                    </button>
                </div>
            </div>

            {verificationResult && (
                <div className={cn(
                    "p-4 rounded border animate-in slide-in-from-top-2 mb-6",
                    verificationResult.valid ? "bg-primary/10 border-primary/20" : "bg-destructive/15 border-destructive/30"
                )}>
                    <div className="flex items-center gap-3">
                        <AppIcon name={verificationResult.valid ? 'verified' : 'warning'} className={cn("text-lg", verificationResult.valid ? "text-primary" : "text-destructive-text")} />
                        <div>
                            <p className="text-[10px] font-bold text-white uppercase tracking-wider">
                                {verificationResult.valid ? 'Audit Check Passed' : 'Integrity Check Failed'}
                            </p>
                            <p className="text-[9px] text-[#a1a1aa] mt-1">
                                {verificationResult.valid
                                    ? `Verified ${verificationResult.verified ?? 0} entries. ${verificationResult.checkpoint_verified ? "Checkpoint verified." : "No verified checkpoint."} ${verificationResult.legacy_entries ? "Legacy records exclude IP and row ID." : ""}`
                                    : verificationResult.error || 'Chain integrity compromised.'}
                            </p>
                        </div>
                    </div>
                </div>
            )}

            <div className="bg-[#121214] border border-[#27272a] rounded overflow-hidden">
                <table className="w-full text-left text-xs">
                    <thead className="bg-[#18181b] text-[9px] font-bold uppercase tracking-widest text-[#a1a1aa] border-b border-[#27272a]">
                        <tr>
                            <th className="px-4 py-4">Timestamp</th>
                            <th className="px-4 py-4">User</th>
                            <th className="px-4 py-4">Action</th>
                            <th className="px-4 py-4">Details</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-[#27272a]">
                        {auditLoading ? (
                            <tr><td colSpan={4} className="px-4 py-8 text-center text-[#a1a1aa]">Loading logs...</td></tr>
                        ) : auditLogs.length === 0 ? (
                            <tr><td colSpan={4} className="px-4 py-8 text-center text-[#a1a1aa]">No audit entries found</td></tr>
                        ) : auditLogs.map((log, i) => (
                            <tr key={log.id ?? i} className="hover:bg-white/[0.02] transition-colors">
                                <td className="px-4 py-4 font-mono text-[#a1a1aa] text-[10px]">
                                    {formatLocalTimestamp(log.timestamp || log.created_at)}
                                </td>
                                <td className="px-4 py-4 font-mono text-white">{log.username}</td>
                                <td className="px-4 py-4">
                                    <span className="px-2 py-1 rounded bg-[#18181b] border border-[#27272a] text-[9px] font-bold uppercase tracking-widest">
                                        {log.action}
                                    </span>
                                </td>
                                <td className="px-4 py-4 text-[#a1a1aa]">{log.detail || log.message}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>

            {auditVerificationHistory.length > 0 && (
                <div className="space-y-4">
                    <h4 className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Verification History</h4>
                    <div className="bg-[#121214] border border-[#27272a] rounded overflow-hidden">
                        <table className="w-full text-left text-[10px]">
                            <thead className="bg-[#18181b] text-[8px] font-bold uppercase tracking-widest text-[#a1a1aa] border-b border-[#27272a]">
                                <tr>
                                    <th className="px-4 py-3">Timestamp</th>
                                    <th className="px-4 py-3">Result</th>
                                    <th className="px-4 py-3">Entries</th>
                                    <th className="px-4 py-3">Details</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-[#27272a]">
                                {auditVerificationHistory.map((h, i) => (
                                    <tr key={h.id ?? i} className="hover:bg-white/[0.01]">
                                        <td className="px-4 py-3 text-[#a1a1aa]">
                                            {h.timestamp || h.verified_at ? new Date(String(h.timestamp || h.verified_at)).toLocaleString() : '—'}
                                        </td>
                                        <td className="px-4 py-3">
                                            {h.valid ? (
                                                <span className="text-primary font-bold">VALID</span>
                                            ) : (
                                                <span className="text-destructive font-bold">FAILED</span>
                                            )}
                                        </td>
                                        <td className="px-4 py-3 text-white">{h.total_entries}</td>
                                        <td className="px-4 py-3 text-[#a1a1aa]">{h.error_message || 'OK'}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            )}
        </div>
    )
}
