import { useEffect, useState } from 'react'
import { X, Printer, AlertCircle } from 'lucide-react'
import { api } from '../../lib/api'
import { Modal } from '../ui/Modal'

interface BarcodeLabelModalProps {
    open: boolean
    onClose: () => void
    defaultBarcodes?: string[]
}

export function BarcodeLabelModal({ open, onClose, defaultBarcodes = [] }: BarcodeLabelModalProps) {
    const defaultJoined = defaultBarcodes.join(', ')
    const [mode, setMode] = useState<'list' | 'range'>(defaultBarcodes.length > 0 ? 'list' : 'range')
    const [barcodeList, setBarcodeList] = useState(defaultJoined)
    const [prefix, setPrefix] = useState('FS')
    const [start, setStart] = useState(1)
    const [count, setCount] = useState(30)
    const [mediaSuffix, setMediaSuffix] = useState('')
    const [layout, setLayout] = useState<'avery_5160' | 'a4_grid' | 'letter_grid'>('avery_5160')
    const [colorCoded, setColorCoded] = useState(true)
    const [busy, setBusy] = useState(false)
    const [error, setError] = useState<string | null>(null)

    useEffect(() => {
        if (!open) return
        setBarcodeList(defaultJoined)
        setMode(defaultJoined ? 'list' : 'range')
        setMediaSuffix('')
        setError(null)
    }, [open, defaultJoined])

    const handleGenerate = async () => {
        setBusy(true)
        setError(null)
        try {
            if (mode === 'list') {
                const parsed = barcodeList
                    .split(/[\s,]+/)
                    .map((s) => s.trim().toUpperCase())
                    .filter(Boolean)
                if (parsed.length === 0) {
                    setError('Enter at least one valid LTO barcode.')
                    return
                }
                await api.generateBarcodeLabelsPdf({ barcodes: parsed, layout, color_coded: colorCoded })
            } else {
                await api.generateBarcodeLabelsPdf({
                    prefix: prefix.trim().toUpperCase(),
                    start,
                    count,
                    media_suffix: mediaSuffix,
                    layout,
                    color_coded: colorCoded,
                })
            }
            onClose()
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Failed to generate barcode labels PDF')
        } finally {
            setBusy(false)
        }
    }

    return (
        <Modal
            isOpen={open}
            onClose={onClose}
            ariaLabel="Generate Code-39 Barcode Labels"
            panelClassName="w-full max-w-lg rounded-lg border border-zinc-700 bg-zinc-900 text-zinc-100 shadow-2xl"
        >
                <div className="flex items-center justify-between border-b border-zinc-800 px-5 py-4">
                    <div className="flex items-center gap-2">
                        <Printer className="h-5 w-5 text-emerald-400" />
                        <h2 className="text-base font-semibold">Printable Code-39 Barcode Labels</h2>
                    </div>
                    <button onClick={onClose} className="rounded p-1 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100" aria-label="Close barcode modal">
                        <X className="h-4 w-4" />
                    </button>
                </div>

                <div className="space-y-4 p-5 text-sm">
                    <div className="flex gap-2">
                        <button
                            type="button"
                            onClick={() => setMode('range')}
                            className={`rounded px-3 py-1.5 font-medium ${mode === 'range' ? 'bg-emerald-600 text-white' : 'bg-zinc-800 text-zinc-300'}`}
                        >
                            Sequential Range
                        </button>
                        <button
                            type="button"
                            onClick={() => setMode('list')}
                            className={`rounded px-3 py-1.5 font-medium ${mode === 'list' ? 'bg-emerald-600 text-white' : 'bg-zinc-800 text-zinc-300'}`}
                        >
                            Specific Barcodes
                        </button>
                    </div>

                    {mode === 'list' ? (
                        <div>
                            <label className="mb-1 block text-xs text-zinc-400">Barcodes (comma or newline separated, 6 chars + L1-L9/M8/M9/CU)</label>
                            <textarea
                                value={barcodeList}
                                onChange={(e) => setBarcodeList(e.target.value)}
                                rows={3}
                                placeholder="FS0001L5, FS0002L9, CLN001CU"
                                className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-100"
                            />
                        </div>
                    ) : (
                        <div className="grid grid-cols-2 gap-3">
                            <div>
                                <label className="mb-1 block text-xs text-zinc-400">Prefix (1–5 chars)</label>
                                <input value={prefix} onChange={(e) => setPrefix(e.target.value)} maxLength={5} className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 font-mono uppercase" />
                            </div>
                            <div>
                                <label htmlFor="barcode-media-suffix" className="mb-1 block text-xs text-zinc-400">Media Suffix</label>
                                <select id="barcode-media-suffix" value={mediaSuffix} onChange={(e) => setMediaSuffix(e.target.value)} className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5">
                                    <option value="" disabled>Select media suffix</option>
                                    {['L5', 'L6', 'L7', 'L8', 'L9', 'M8', 'M9', 'CU'].map((s) => (
                                        <option key={s} value={s}>{s}</option>
                                    ))}
                                </select>
                            </div>
                            <div>
                                <label className="mb-1 block text-xs text-zinc-400">Start Number</label>
                                <input type="number" min={0} value={start} onChange={(e) => setStart(Number(e.target.value))} className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5" />
                            </div>
                            <div>
                                <label className="mb-1 block text-xs text-zinc-400">Count (max 600)</label>
                                <input type="number" min={1} max={600} value={count} onChange={(e) => setCount(Number(e.target.value))} className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5" />
                            </div>
                        </div>
                    )}

                    <div className="grid grid-cols-2 gap-3">
                        <div>
                            <label className="mb-1 block text-xs text-zinc-400">Sheet Template</label>
                            <select value={layout} onChange={(e) => setLayout(e.target.value as 'avery_5160' | 'a4_grid' | 'letter_grid')} className="w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5">
                                <option value="avery_5160">Avery 5160 (Letter 3×10)</option>
                                <option value="a4_grid">A4 Grid (3×10)</option>
                                <option value="letter_grid">Letter Spine (2×5)</option>
                            </select>
                        </div>
                        <label className="flex items-center gap-2 self-end pb-1.5 text-xs text-zinc-300">
                            <input type="checkbox" checked={colorCoded} onChange={(e) => setColorCoded(e.target.checked)} />
                            Color-coded LTO digit blocks
                        </label>
                    </div>

                    <p className="text-xs text-zinc-400">
                        Print at 100% scale (disable &quot;Fit to page&quot;) for accurate Code-39 scanner decoding.
                    </p>

                    {error && (
                        <div className="flex items-center gap-2 rounded border border-red-800 bg-red-950/50 px-3 py-2 text-xs text-red-300">
                            <AlertCircle className="h-4 w-4 shrink-0" />
                            <span>{error}</span>
                        </div>
                    )}
                </div>

                <div className="flex justify-end gap-2 border-t border-zinc-800 px-5 py-3">
                    <button type="button" onClick={onClose} className="rounded border border-zinc-700 px-4 py-1.5 text-sm text-zinc-300 hover:bg-zinc-800">Cancel</button>
                    <button type="button" disabled={busy || (mode === 'range' && !mediaSuffix)} onClick={handleGenerate} className="rounded bg-emerald-600 px-4 py-1.5 text-sm font-medium text-white hover:bg-emerald-500 disabled:opacity-50">
                        {busy ? 'Generating…' : 'Download PDF'}
                    </button>
                </div>
        </Modal>
    )
}
