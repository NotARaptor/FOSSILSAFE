import { useState, useEffect, useRef } from "react"
import { api } from "@/lib/api"
import { cn } from "@/lib/utils"
import { useDemoMode } from "@/lib/demoModeData"
import { isEligibleDataTape } from "@/lib/media"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"

interface ExternalCatalogImportModalProps {
    isOpen: boolean
    onClose: () => void
    tapes?: Array<{ barcode: string; alias?: string; status: string; is_cleaning_tape?: boolean; is_placeholder?: boolean }>
}

export default function ExternalCatalogImportModal({ isOpen, onClose, tapes = [] }: ExternalCatalogImportModalProps) {
    const { isDemoMode } = useDemoMode()
    const [step, setStep] = useState<'upload' | 'scan' | 'success'>('upload')
    const [selectedTape, setSelectedTape] = useState('')
    const [importType, setImportType] = useState<'file' | 'tape'>('tape')
    const [selectedFileName, setSelectedFileName] = useState('')
    const [parsedCatalog, setParsedCatalog] = useState<Record<string, unknown> | null>(null)
    const [allowUntrusted, setAllowUntrusted] = useState(false)
    const [resultSummary, setResultSummary] = useState('')
    const [error, setError] = useState('')
    const fileInputRef = useRef<HTMLInputElement | null>(null)

    const eligibleTapes = tapes.filter((t) => isEligibleDataTape(t, 'recovery'))

    useEffect(() => {
        if (isOpen) {
            setStep('upload')
            setSelectedTape('')
            setImportType('tape')
            setSelectedFileName('')
            setParsedCatalog(null)
            setAllowUntrusted(false)
            setResultSummary('')
            setError('')
        }
    }, [isOpen])

    const handleFilePicked = async (file: File | undefined) => {
        setError('')
        setParsedCatalog(null)
        setSelectedFileName('')
        if (!file) return

        try {
            const text = typeof file.text === 'function'
                ? await file.text()
                : await new Promise<string>((resolve, reject) => {
                      const reader = new FileReader()
                      reader.onload = () => resolve(String(reader.result ?? ''))
                      reader.onerror = () => reject(reader.error ?? new Error('Failed to read file'))
                      reader.readAsText(file)
                  })
            const parsed = JSON.parse(text)
            if (!parsed || typeof parsed !== 'object' || (!Array.isArray(parsed.backup_sets) && !Array.isArray(parsed.files))) {
                setError("Invalid catalog file: JSON must contain a 'backup_sets' or 'files' array.")
                return
            }
            setParsedCatalog(parsed)
            setSelectedFileName(file.name)
        } catch {
            setError('Failed to parse catalog file. Select a valid UTF-8 JSON export.')
        }
    }

    const handleImport = async () => {
        if (importType === 'tape' && !selectedTape) return
        if (importType === 'file' && !parsedCatalog && !isDemoMode) return

        setStep('scan')
        setError('')

        if (isDemoMode) {
            await new Promise((r) => setTimeout(r, 400))
            setResultSummary('Demo catalog merged.')
            setStep('success')
            return
        }

        try {
            if (importType === 'file' && parsedCatalog) {
                const res = await api.importCatalogFile(parsedCatalog, allowUntrusted)
                if (!res.success) {
                    throw new Error(res.error || 'Catalog file import failed')
                }
                setResultSummary(res.data?.message || `Imported ${res.data?.catalog_info?.total_files ?? 0} file entries from ${selectedFileName}.`)
                setStep('success')
                return
            }

            const res = await api.importCatalog(selectedTape, allowUntrusted)
            if (!res.success) {
                throw new Error(res.error || 'Tape catalog import failed')
            }
            setResultSummary(res.data?.message || `External catalog imported from tape ${selectedTape}.`)
            setStep('success')
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Import failed')
            setStep('upload')
        }
    }

    const submitDisabled =
        importType === 'tape'
            ? !selectedTape
            : !isDemoMode && !parsedCatalog

    return (
        <Modal
            isOpen={isOpen}
            onClose={onClose}
            titleId="external-import-title"
            closeOnBackdrop={step !== 'scan'}
            closeOnEscape={step !== 'scan'}
            panelClassName="w-full max-w-lg bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden"
        >
                <div className="flex items-center justify-between px-6 py-4 border-b border-[#27272a]">
                    <div className="flex items-center gap-3">
                        <AppIcon name="input" className="text-primary text-lg" />
                        <h2 id="external-import-title" className="text-sm font-bold text-white uppercase tracking-wider">Import External Catalog</h2>
                    </div>
                    {step !== 'scan' && (
                        <button type="button" onClick={onClose} aria-label="Close import modal" className="text-[#a1a1aa] hover:text-white transition-colors">
                            <AppIcon name="close" className="text-lg" />
                        </button>
                    )}
                </div>

                <div className="p-6">
                    {step === 'upload' && (
                        <div className="space-y-4">
                            {error && (
                                <div role="alert" className="p-3 rounded bg-destructive/10 border border-destructive/30 text-destructive-text text-xs">
                                    {error}
                                </div>
                            )}

                            <div className="flex gap-4">
                                <button
                                    type="button"
                                    onClick={() => { setImportType('tape'); setError('') }}
                                    className={cn(
                                        "flex-1 p-4 rounded border transition-all text-left",
                                        importType === 'tape' ? "bg-primary/5 border-primary" : "bg-black/20 border-[#27272a]"
                                    )}
                                >
                                    <span className="text-xs font-bold text-white uppercase block mb-1">Recovery Tape</span>
                                    <p className="text-[11px] text-[#a1a1aa]">Restore DR archive/catalog from a foreign tape.</p>
                                </button>
                                <button
                                    type="button"
                                    onClick={() => { setImportType('file'); setError('') }}
                                    className={cn(
                                        "flex-1 p-4 rounded border transition-all text-left",
                                        importType === 'file' ? "bg-primary/5 border-primary" : "bg-black/20 border-[#27272a]"
                                    )}
                                >
                                    <span className="text-xs font-bold text-white uppercase block mb-1">Catalog JSON File</span>
                                    <p className="text-[11px] text-[#a1a1aa]">Import an exported JSON catalog manifest.</p>
                                </button>
                            </div>

                            {importType === 'file' ? (
                                <div>
                                    <input
                                        ref={fileInputRef}
                                        type="file"
                                        accept=".json,application/json"
                                        aria-label="Select external catalog JSON file"
                                        onChange={(e) => void handleFilePicked(e.target.files?.[0])}
                                        className="hidden"
                                    />
                                    <button
                                        type="button"
                                        onClick={() => fileInputRef.current?.click()}
                                        className="w-full border-2 border-dashed border-[#27272a] rounded-lg p-8 flex flex-col items-center justify-center hover:border-primary/50 transition-colors bg-black/20"
                                    >
                                        <AppIcon name="upload_file" className="text-4xl text-[#a1a1aa] mb-2" />
                                        <p className="text-sm font-bold text-white">
                                            {selectedFileName || 'Choose Catalog JSON File'}
                                        </p>
                                        <p className="text-xs text-[#a1a1aa] mt-1">
                                            {parsedCatalog
                                                ? `${Array.isArray(parsedCatalog.backup_sets) ? parsedCatalog.backup_sets.length : 0} backup set(s) ready to import`
                                                : 'Click to browse local JSON catalog export'}
                                        </p>
                                    </button>
                                </div>
                            ) : (
                                <div className="space-y-2">
                                    <label htmlFor="external-recovery-tape" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">
                                        Recovery Data Tape
                                    </label>
                                    <select
                                        id="external-recovery-tape"
                                        value={selectedTape}
                                        onChange={(e) => setSelectedTape(e.target.value)}
                                        className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-3 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all"
                                    >
                                        <option value="">Select a data tape...</option>
                                        {eligibleTapes.map(t => (
                                            <option key={t.barcode} value={t.barcode}>
                                                {t.barcode} {t.alias ? `(${t.alias})` : ''}
                                            </option>
                                        ))}
                                    </select>
                                </div>
                            )}

                            <div className="p-3 rounded bg-amber-500/10 border border-amber-500/30 space-y-1.5">
                                <label className="flex items-start gap-2 cursor-pointer text-xs text-amber-100">
                                    <input
                                        type="checkbox"
                                        checked={allowUntrusted}
                                        onChange={(e) => setAllowUntrusted(e.target.checked)}
                                        className="mt-0.5"
                                    />
                                    <span>
                                        Allow untrusted / unsigned catalog (bypasses cryptographic verification — use only for trusted legacy recovery media)
                                    </span>
                                </label>
                            </div>

                            <div className="flex justify-end gap-2 pt-4">
                                <button type="button" onClick={onClose} className="px-4 py-2 text-xs font-bold text-[#a1a1aa] hover:text-white uppercase tracking-wider">
                                    Cancel
                                </button>
                                <button
                                    type="button"
                                    onClick={() => void handleImport()}
                                    disabled={submitDisabled}
                                    className={cn(
                                        "px-6 py-2 bg-primary hover:bg-green-400 text-black text-xs font-bold uppercase tracking-wider rounded transition-all",
                                        submitDisabled && "opacity-50 cursor-not-allowed"
                                    )}
                                >
                                    {isDemoMode ? 'Start Import (Demo)' : 'Start Import'}
                                </button>
                            </div>
                        </div>
                    )}

                    {step === 'scan' && (
                        <div className="space-y-4 text-center py-8">
                            <AppIcon name="sync" className="text-4xl text-primary animate-spin mx-auto" />
                            <div>
                                <h3 className="text-white font-bold uppercase tracking-wider">Importing Catalog...</h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">Verifying signature and importing records</p>
                            </div>
                        </div>
                    )}

                    {step === 'success' && (
                        <div className="space-y-4 text-center py-8">
                            <AppIcon name="check_circle" className="text-5xl text-primary mx-auto" />
                            <div>
                                <h3 className="text-white font-bold uppercase tracking-wider">Import Complete</h3>
                                <p className="text-xs text-[#a1a1aa] mt-2">{resultSummary || 'External catalog merged successfully.'}</p>
                            </div>
                            <button
                                type="button"
                                onClick={onClose}
                                className="mt-4 px-6 py-2 bg-[#27272a] hover:bg-white/10 text-white text-xs font-bold uppercase tracking-wider rounded"
                            >
                                Close
                            </button>
                        </div>
                    )}
                </div>
        </Modal>
    )
}
