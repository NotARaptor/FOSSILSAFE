import { useEffect, useState } from 'react'
import { X, History, AlertTriangle, Wrench } from 'lucide-react'
import { api } from '../../lib/api'
import { Modal } from '../ui/Modal'

interface LtfsRollbackModalProps {
    open: boolean
    barcode: string
    drive?: number
    onClose: () => void
}

interface Generation {
    generation: number
    timestamp?: string | null
    partition?: string | null
    volume_uuid?: string | null
    state: string
}

export function LtfsRollbackModal({ open, barcode, drive = 0, onClose }: LtfsRollbackModalProps) {
    const [generations, setGenerations] = useState<Generation[]>([])
    const [selectedGen, setSelectedGen] = useState<number | null>(null)
    const [confirmPhrase, setConfirmPhrase] = useState('')
    const [busyAction, setBusyAction] = useState<'inspect' | 'rollback' | 'repair' | null>(null)
    const [message, setMessage] = useState<string | null>(null)
    const [error, setError] = useState<string | null>(null)

    useEffect(() => {
        setGenerations([])
        setSelectedGen(null)
        setConfirmPhrase('')
        setMessage(null)
        setError(null)
        setBusyAction(null)
    }, [open, barcode, drive])

    const busy = busyAction !== null
    const requiredRollbackPhrase = selectedGen !== null ? `ROLLBACK ${barcode.toUpperCase()} GEN ${selectedGen}` : ''

    const handleInspect = async () => {
        setBusyAction('inspect')
        setError(null)
        setMessage(null)
        try {
            const res = await api.listLtfsGenerations(barcode, drive)
            if (!res.success || !res.data) {
                setError(res.error || 'Failed to inspect LTFS generations')
                return
            }
            setGenerations(res.data.generations || [])
            setSelectedGen(null)
            setMessage(`Found ${(res.data.generations || []).length} index generation(s) on ${barcode}.`)
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Inspection failed')
        } finally {
            setBusyAction(null)
        }
    }

    const handleRollback = async () => {
        if (selectedGen === null) return
        setBusyAction('rollback')
        setError(null)
        setMessage(null)
        try {
            const res = await api.rollbackLtfsIndex(barcode, selectedGen, confirmPhrase, drive)
            if (!res.success) {
                setError(res.error || 'Rollback failed')
                return
            }
            setMessage(`Rolled back ${barcode} to generation ${selectedGen}.`)
            setConfirmPhrase('')
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Rollback failed')
        } finally {
            setBusyAction(null)
        }
    }

    const handleRepair = async () => {
        setBusyAction('repair')
        setError(null)
        setMessage(null)
        try {
            const res = await api.repairLtfsConsistency(barcode, confirmPhrase, drive)
            if (!res.success) {
                setError(res.error || 'Consistency repair failed')
                return
            }
            setMessage(`Consistency repair completed for ${barcode}.`)
            setConfirmPhrase('')
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Repair failed')
        } finally {
            setBusyAction(null)
        }
    }

    return (
        <Modal
            isOpen={open}
            onClose={onClose}
            ariaLabel="LTFS Index Inspection and Rollback"
            panelClassName="w-full max-w-2xl rounded-lg border border-zinc-700 bg-zinc-900 text-zinc-100 shadow-2xl"
        >
                <div className="flex items-center justify-between border-b border-zinc-800 px-5 py-4">
                    <div className="flex items-center gap-2">
                        <History className="h-5 w-5 text-amber-400" />
                        <h2 className="text-base font-semibold">LTFS Index Inspection &amp; Rollback — {barcode}</h2>
                    </div>
                    <button onClick={onClose} className="rounded p-1 text-zinc-400 hover:bg-zinc-800" aria-label="Close LTFS modal">
                        <X className="h-4 w-4" />
                    </button>
                </div>

                <div className="space-y-4 p-5 text-sm">
                    <div className="flex items-start gap-2 rounded border border-amber-700/60 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
                        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                        <span>
                            Admin-only recovery tool. Cartridge must be unmounted with no active jobs. Rolling back discards access to later unindexed or newer index generations.
                        </span>
                    </div>

                    <div className="flex items-center gap-2">
                        <button type="button" disabled={busy} onClick={handleInspect} className="rounded bg-zinc-800 px-3 py-1.5 text-xs font-medium hover:bg-zinc-700 disabled:opacity-50">
                            {busyAction === 'inspect' ? 'Inspecting…' : 'Inspect Index Generations (Read-Only)'}
                        </button>
                    </div>

                    {generations.length > 0 && (
                        <div className="max-h-52 overflow-y-auto rounded border border-zinc-800">
                            <table className="w-full text-left text-xs">
                                <thead className="bg-zinc-800/80 text-zinc-300">
                                    <tr>
                                        <th className="px-3 py-2">Select</th>
                                        <th className="px-3 py-2">Generation</th>
                                        <th className="px-3 py-2">Timestamp</th>
                                        <th className="px-3 py-2">Partition</th>
                                        <th className="px-3 py-2">State</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {generations.map((g) => (
                                        <tr key={g.generation} className="border-t border-zinc-800 hover:bg-zinc-800/40">
                                            <td className="px-3 py-1.5">
                                                <input type="radio" name="ltfs-gen" checked={selectedGen === g.generation} onChange={() => setSelectedGen(g.generation)} />
                                            </td>
                                            <td className="px-3 py-1.5 font-mono">{g.generation}</td>
                                            <td className="px-3 py-1.5">{g.timestamp || '—'}</td>
                                            <td className="px-3 py-1.5">{g.partition || '—'}</td>
                                            <td className="px-3 py-1.5">{g.state}</td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    )}

                    <div>
                        <label className="mb-1 block text-xs text-zinc-400">
                            Typed Confirmation ({requiredRollbackPhrase || `REPAIR ${barcode.toUpperCase()}`})
                        </label>
                        <input
                            value={confirmPhrase}
                            onChange={(e) => setConfirmPhrase(e.target.value)}
                            placeholder={requiredRollbackPhrase || `REPAIR ${barcode.toUpperCase()}`}
                            className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 font-mono text-xs"
                        />
                    </div>

                    {message && <div className="rounded border border-emerald-800 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">{message}</div>}
                    {error && <div className="rounded border border-red-800 bg-red-950/40 px-3 py-2 text-xs text-red-300">{error}</div>}
                </div>

                <div className="flex justify-between gap-2 border-t border-zinc-800 px-5 py-3">
                    <button
                        type="button"
                        disabled={busy || confirmPhrase.trim().toUpperCase() !== `REPAIR ${barcode.toUpperCase()}`}
                        onClick={handleRepair}
                        className="flex items-center gap-1.5 rounded border border-amber-700 px-3 py-1.5 text-xs text-amber-200 hover:bg-amber-950/50 disabled:opacity-40"
                    >
                        <Wrench className="h-3.5 w-3.5" />
                        {busyAction === 'repair' ? 'Repairing…' : 'Consistency Repair'}
                    </button>
                    <div className="flex gap-2">
                        <button type="button" onClick={onClose} className="rounded border border-zinc-700 px-4 py-1.5 text-sm text-zinc-300 hover:bg-zinc-800">Close</button>
                        <button
                            type="button"
                            disabled={busy || selectedGen === null || confirmPhrase.trim().toUpperCase() !== requiredRollbackPhrase}
                            onClick={handleRollback}
                            className="rounded bg-red-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-red-500 disabled:opacity-40"
                        >
                            {busyAction === 'rollback' ? 'Rolling back…' : 'Roll Back Index'}
                        </button>
                    </div>
                </div>
        </Modal>
    )
}
