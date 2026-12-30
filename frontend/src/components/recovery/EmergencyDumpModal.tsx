import { useState, useEffect, useRef } from "react"
import { api } from "@/lib/api"
import { useDemoMode } from "@/lib/demoModeData"
import { isEligibleDataTape } from "@/lib/media"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"

interface EmergencyDumpModalProps {
    isOpen: boolean
    onClose: () => void
    tapes: Array<{ barcode: string; alias?: string; status: string; is_cleaning_tape?: boolean; is_placeholder?: boolean }>
}

export default function EmergencyDumpModal({ isOpen, onClose, tapes }: EmergencyDumpModalProps) {
    const { isDemoMode } = useDemoMode()
    const [step, setStep] = useState<'select' | 'confirm' | 'progress' | 'complete' | 'error'>('select')
    const [selectedBarcode, setSelectedBarcode] = useState('')
    const [destinationPath, setDestinationPath] = useState('/var/lib/fossilsafe/restore/emergency_dump')
    const [progress, setProgress] = useState(0)
    const [logs, setLogs] = useState<string[]>([])
    const [loading, setLoading] = useState(false)
    const [error, setError] = useState<string | null>(null)
    const [jobId, setJobId] = useState<number | null>(null)
    const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)

    const eligibleTapes = tapes.filter((t) => isEligibleDataTape(t, 'recovery'))

    const stopPolling = () => {
        if (pollTimerRef.current) {
            clearInterval(pollTimerRef.current)
            pollTimerRef.current = null
        }
    }

    useEffect(() => {
        if (isOpen) {
            stopPolling()
            setStep('select')
            setProgress(0)
            setLogs([])
            setSelectedBarcode('')
            setError(null)
            setJobId(null)
            setLoading(false)
        } else {
            stopPolling()
        }
        return () => stopPolling()
    }, [isOpen])

    const handleClose = () => {
        if (loading || step === 'progress') return
        stopPolling()
        onClose()
    }

    const handleDump = () => {
        if (!selectedBarcode || !destinationPath.trim()) return
        setError(null)
        setStep('confirm')
    }

    const startJobPolling = (id: number) => {
        stopPolling()
        const pollOnce = async () => {
            try {
                const jobRes = await api.getJob(id)
                const logLines = jobRes.data?.logs
                if (Array.isArray(logLines) && logLines.length > 0) {
                    setLogs(logLines.map((entry) => (typeof entry === 'string' ? entry : (entry.message || ''))))
                }
                const job = jobRes.data?.job
                if (jobRes.success && job) {
                    const status = (job.status || '').toLowerCase()
                    if (typeof job.progress === 'number') {
                        setProgress(job.progress)
                    }
                    if (status === 'completed' || status === 'success' || status === 'warning') {
                        stopPolling()
                        setProgress(100)
                        setLoading(false)
                        setStep('complete')
                    } else if (status === 'failed' || status === 'error' || status === 'cancelled' || status === 'aborted') {
                        stopPolling()
                        setLoading(false)
                        setError(job.error_message || job.error || `Emergency dump job ${id} ended with status '${status}'`)
                        setStep('error')
                    }
                }
            } catch (err) {
                stopPolling()
                setLoading(false)
                setError(err instanceof Error ? err.message : 'Lost connection while monitoring dump job')
                setStep('error')
            }
        }

        void pollOnce()
        pollTimerRef.current = setInterval(() => {
            void pollOnce()
        }, 1000)
    }

    const handleStartDump = async () => {
        setLoading(true)
        setError(null)
        setStep('progress')
        setProgress(5)
        setLogs([`[INIT] Submitting emergency dump for tape ${selectedBarcode} -> ${destinationPath.trim()}...`])

        if (isDemoMode) {
            const steps = [
                'Mounting tape drive...',
                'Rewinding tape...',
                'Reading sequential blocks...',
                'Dump complete.',
            ]
            for (let i = 0; i < steps.length; i++) {
                await new Promise((r) => setTimeout(r, 400))
                setLogs((prev) => [...prev, `[INFO] ${steps[i]}`])
                setProgress(((i + 1) / steps.length) * 100)
            }
            setLoading(false)
            setStep('complete')
            return
        }

        try {
            const res = await api.startEmergencyDump(selectedBarcode, destinationPath.trim())
            if (!res.success || !res.data?.job_id) {
                throw new Error(res.error || 'Failed to start dump')
            }
            const id = res.data.job_id
            setJobId(id)
            setLogs((prev) => [...prev, `[INFO] Emergency dump job #${id} queued. Tracking progress...`])
            startJobPolling(id)
        } catch (e) {
            const msg = e instanceof Error ? e.message : String(e)
            setLogs((prev) => [...prev, `[ERROR] ${msg}`])
            setError(msg)
            setLoading(false)
            setStep('error')
        }
    }

    return (
        <Modal
            isOpen={isOpen}
            onClose={handleClose}
            titleId="emergency-dump-title"
            closeOnBackdrop={step !== 'progress'}
            closeOnEscape={step !== 'progress'}
            panelClassName="w-full max-w-lg bg-[#121214] border border-destructive/50 rounded-lg shadow-2xl overflow-hidden"
        >
                <div className="flex items-center justify-between px-6 py-4 border-b border-[#27272a] bg-destructive/10">
                    <div className="flex items-center gap-3">
                        <AppIcon name="sos" className="text-destructive-text" />
                        <div>
                            <h2 id="emergency-dump-title" className="text-sm font-bold text-white uppercase tracking-wider">Emergency Tape Dump</h2>
                            {jobId !== null && (
                                <p className="text-[10px] font-mono text-[#a1a1aa]">JOB #{jobId}</p>
                            )}
                        </div>
                    </div>
                    {step !== 'progress' && (
                        <button type="button" onClick={handleClose} aria-label="Close emergency dump dialog" className="text-[#a1a1aa] hover:text-white transition-colors">
                            <AppIcon name="close" className="text-lg" />
                        </button>
                    )}
                </div>

                <div className="p-6">
                    {step === 'select' && (
                        <div className="space-y-4">
                            <div className="p-3 rounded bg-destructive/10 border border-destructive/30 text-destructive-text text-xs leading-relaxed">
                                <strong className="uppercase">Warning:</strong> This performs a raw sequential read from tape without catalog filtering. Use only if catalog rebuild fails.
                            </div>

                            <div className="space-y-2">
                                <label htmlFor="dump-source-tape" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                                    Select Source Tape
                                </label>
                                <select
                                    id="dump-source-tape"
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-destructive/50 outline-none"
                                    value={selectedBarcode}
                                    onChange={(e) => setSelectedBarcode(e.target.value)}
                                >
                                    <option value="">-- Select Data Tape --</option>
                                    {eligibleTapes.length > 0 ? (
                                        eligibleTapes.map((t) => (
                                            <option key={t.barcode} value={t.barcode}>
                                                {t.barcode} ({t.status})
                                            </option>
                                        ))
                                    ) : (
                                        <option value="" disabled>
                                            No eligible data tapes available
                                        </option>
                                    )}
                                </select>
                            </div>

                            <div className="space-y-2">
                                <label htmlFor="dump-destination-path" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                                    Destination Path
                                </label>
                                <input
                                    id="dump-destination-path"
                                    type="text"
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-destructive/50 outline-none font-mono"
                                    value={destinationPath}
                                    onChange={(e) => setDestinationPath(e.target.value)}
                                />
                            </div>

                            {error && (
                                <div role="alert" className="p-3 rounded bg-destructive/10 border border-destructive/30 text-destructive-text text-xs font-mono">
                                    {error}
                                </div>
                            )}

                            <div className="flex justify-end gap-3 mt-6">
                                <button
                                    type="button"
                                    onClick={handleClose}
                                    className="px-4 py-2 rounded text-[#a1a1aa] hover:text-white hover:bg-[#27272a] transition-colors text-xs font-bold uppercase tracking-wider"
                                >
                                    Cancel
                                </button>
                                <button
                                    type="button"
                                    onClick={handleDump}
                                    disabled={!selectedBarcode || !destinationPath.trim()}
                                    className="px-4 py-2 rounded bg-destructive text-white hover:bg-red-600 transition-colors text-xs font-bold uppercase tracking-wider flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                                >
                                    <AppIcon name="warning" className="text-sm" />
                                    Review Dump
                                </button>
                            </div>
                        </div>
                    )}

                    {step === 'confirm' && (
                        <div className="space-y-6 text-center">
                            <AppIcon name="warning" className="text-4xl text-destructive-text mx-auto" />
                            <div className="space-y-2">
                                <h3 className="text-white font-bold uppercase tracking-wider">Confirm Emergency Dump</h3>
                                <p className="text-xs text-[#a1a1aa]">
                                    Dump raw contents of <strong className="text-white font-mono">{selectedBarcode}</strong> to{' '}
                                    <strong className="text-white font-mono">{destinationPath.trim()}</strong>.
                                </p>
                            </div>
                            <div className="pt-4 flex justify-center gap-3">
                                <button
                                    type="button"
                                    onClick={() => setStep('select')}
                                    className="px-4 py-2 text-xs font-bold text-[#a1a1aa] hover:text-white uppercase tracking-wider"
                                >
                                    Back
                                </button>
                                <button
                                    type="button"
                                    onClick={() => void handleStartDump()}
                                    className="px-4 py-2 bg-destructive hover:bg-red-600 text-white text-xs font-bold uppercase tracking-wider rounded"
                                >
                                    Start Dump
                                </button>
                            </div>
                        </div>
                    )}

                    {(step === 'progress' || step === 'complete' || step === 'error') && (
                        <div className="space-y-4">
                            <div className="flex items-center justify-between text-xs font-mono">
                                <span className="text-[#a1a1aa] uppercase">
                                    {step === 'progress' ? 'Dump Running...' : step === 'complete' ? 'Dump Completed' : 'Dump Failed'}
                                </span>
                                <span className="text-white">{Math.round(progress)}%</span>
                            </div>
                            <div className="h-1.5 w-full bg-[#27272a] rounded-full overflow-hidden">
                                <div
                                    className={step === 'complete' ? 'h-full bg-primary transition-all duration-300' : 'h-full bg-destructive transition-all duration-300'}
                                    style={{ width: `${Math.min(100, Math.max(5, progress))}%` }}
                                />
                            </div>

                            {error && (
                                <div role="alert" className="p-3 rounded bg-destructive/10 border border-destructive/30 text-destructive-text text-xs font-mono">
                                    {error}
                                </div>
                            )}

                            <div className="h-48 bg-black rounded border border-[#27272a] p-3 font-mono text-[11px] overflow-y-auto custom-scrollbar">
                                {logs.map((log, i) => (
                                    <div key={i} className="text-white/85 border-b border-white/5 pb-0.5 mb-0.5 break-all">
                                        {log}
                                    </div>
                                ))}
                            </div>

                            {step !== 'progress' && (
                                <div className="flex justify-end gap-3">
                                    {step === 'error' && (
                                        <button
                                            type="button"
                                            onClick={() => setStep('select')}
                                            className="px-4 py-2 border border-[#27272a] hover:bg-white/5 text-white text-xs font-bold uppercase tracking-wider rounded"
                                        >
                                            Back
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        onClick={handleClose}
                                        className="px-6 py-2 bg-[#27272a] hover:bg-white/10 text-white text-xs font-bold uppercase tracking-wider rounded"
                                    >
                                        Close
                                    </button>
                                </div>
                            )}
                        </div>
                    )}
                </div>
        </Modal>
    )
}
