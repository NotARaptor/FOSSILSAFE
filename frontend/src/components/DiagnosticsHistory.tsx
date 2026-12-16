import React, { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { formatLocalTimestamp } from '../lib/format'
import { useToast } from '../contexts/ToastContext'
import ConfirmationModal from './ui/ConfirmationModal'
import { FileText, Download, Trash2, CheckCircle, AlertCircle, AlertTriangle, Clock } from 'lucide-react'

interface DiagnosticReport {
    id: number
    overall_status?: string
    status?: string
    summary: string
    timestamp?: string
    created_at?: string
    report_json_path?: string
    report_text_path?: string
}

const DiagnosticsHistory: React.FC = () => {
    const { showToast } = useToast()
    const [reports, setReports] = useState<DiagnosticReport[]>([])
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState<string | null>(null)
    const [deleteId, setDeleteId] = useState<number | null>(null)

    const fetchReports = async () => {
        setLoading(true)
        try {
            const res = await api.getDiagnosticsReports()
            if (res.success && res.data) {
                setReports(res.data.reports || [])
                setError(null)
            } else {
                setError(res.error || 'Failed to fetch reports')
            }
        } catch {
            setError('Network error')
        } finally {
            setLoading(false)
        }
    }

    useEffect(() => {
        void fetchReports()
    }, [])

    const confirmDelete = async () => {
        if (deleteId === null) return
        const id = deleteId
        setDeleteId(null)
        try {
            const res = await api.deleteDiagnosticsReport(id)
            if (res.success) {
                setReports((prev) => prev.filter((r) => r.id !== id))
                showToast(`Diagnostic report #${id} deleted`, 'success')
            } else {
                showToast('Failed to delete report: ' + (res.error || 'Unknown error'), 'error')
            }
        } catch {
            showToast('Network error while deleting report', 'error')
        }
    }

    if (loading) return <div className="p-4 text-[#a1a1aa] text-xs">Loading diagnostic history...</div>
    if (error) return <div className="p-4 text-destructive-text text-xs">Error: {error}</div>

    return (
        <div className="bg-[#121214] border border-[#27272a] rounded-lg overflow-hidden">
            <div className="px-4 py-3 border-b border-[#27272a] bg-[#18181b]/60 flex items-center justify-between">
                <h3 className="text-xs font-bold uppercase tracking-wider text-white flex items-center gap-2">
                    <FileText className="w-4 h-4 text-primary" />
                    Diagnostic Report History
                </h3>
                <button
                    type="button"
                    onClick={() => void fetchReports()}
                    className="text-xs text-primary hover:underline transition-colors"
                >
                    Refresh
                </button>
            </div>

            <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                    <thead>
                        <tr className="bg-[#18181b] text-[#a1a1aa] uppercase text-[10px]">
                            <th className="px-4 py-2 font-bold">Date</th>
                            <th className="px-4 py-2 font-bold">Status</th>
                            <th className="px-4 py-2 font-bold">Summary</th>
                            <th className="px-4 py-2 font-bold text-right">Actions</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-[#27272a]">
                        {reports.length === 0 ? (
                            <tr>
                                <td colSpan={4} className="px-4 py-8 text-center text-[#a1a1aa]">
                                    No historical reports found.
                                </td>
                            </tr>
                        ) : (
                            reports.map((report) => {
                                const rawStatus = String(report.overall_status || report.status || 'unknown').toLowerCase()
                                const dateVal = report.timestamp || report.created_at || ''
                                return (
                                    <tr key={report.id} className="hover:bg-white/5 transition-colors">
                                        <td className="px-4 py-3 text-[#e4e4e7] font-mono whitespace-nowrap">
                                            {dateVal ? formatLocalTimestamp(dateVal) : '--'}
                                        </td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center gap-1.5">
                                                {(rawStatus === 'pass' || rawStatus === 'completed' || rawStatus === 'success') ? (
                                                    <CheckCircle className="w-3.5 h-3.5 text-primary" />
                                                ) : (rawStatus === 'warning' || rawStatus === 'degraded') ? (
                                                    <AlertTriangle className="w-3.5 h-3.5 text-amber-400" />
                                                ) : (rawStatus === 'fail' || rawStatus === 'failed' || rawStatus === 'error') ? (
                                                    <AlertCircle className="w-3.5 h-3.5 text-destructive-text" />
                                                ) : (
                                                    <Clock className="w-3.5 h-3.5 text-[#a1a1aa]" />
                                                )}
                                                <span className="capitalize text-white">{rawStatus}</span>
                                            </div>
                                        </td>
                                        <td className="px-4 py-3 text-[#a1a1aa] max-w-xs truncate" title={report.summary || ''}>
                                            {report.summary || 'None'}
                                        </td>
                                        <td className="px-4 py-3 text-right">
                                            <div className="flex items-center justify-end gap-2">
                                                <button
                                                    type="button"
                                                    onClick={() => void api.downloadBlob(`/api/diagnostics/reports/${report.id}/download?kind=json`, `diagnostics-report-${report.id}.json`)}
                                                    className="p-1.5 hover:bg-white/10 rounded text-primary transition-colors"
                                                    aria-label={`Download JSON report ${report.id}`}
                                                    title="Download JSON"
                                                >
                                                    <Download className="w-3.5 h-3.5" />
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => setDeleteId(report.id)}
                                                    className="p-1.5 hover:bg-destructive/20 rounded text-destructive-text transition-colors"
                                                    aria-label={`Delete report ${report.id}`}
                                                    title="Delete Report"
                                                >
                                                    <Trash2 className="w-3.5 h-3.5" />
                                                </button>
                                            </div>
                                        </td>
                                    </tr>
                                )
                            })
                        )}
                    </tbody>
                </table>
            </div>

            <ConfirmationModal
                isOpen={deleteId !== null}
                onClose={() => setDeleteId(null)}
                onConfirm={() => void confirmDelete()}
                title="Delete Diagnostic Report"
                message={`Delete diagnostic report #${deleteId ?? ''} and its exported files?`}
                variant="danger"
                confirmText="Delete Report"
            />
        </div>
    )
}

export default DiagnosticsHistory
