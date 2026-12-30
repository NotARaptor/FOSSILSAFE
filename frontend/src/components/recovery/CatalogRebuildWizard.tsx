import { useState } from "react"
import { cn } from "@/lib/utils"
import { api } from "@/lib/api"
import { useDemoMode } from "@/lib/demoModeData"
import { formatLocalTimestamp, formatStorageBytes } from "@/lib/format"
import { isEligibleDataTape } from "@/lib/media"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"

type WizardStep = 'source' | 'scan' | 'review' | 'rebuild' | 'success'

interface CatalogRebuildWizardProps {
    isOpen: boolean
    onClose: () => void
    tapes?: Array<{ barcode: string; alias?: string; status: string; is_cleaning_tape?: boolean; is_placeholder?: boolean }>
}

interface CatalogEntry {
    job_id?: number | string
    backup_set_id?: string
    total_files?: number
    files?: unknown[]
    total_bytes?: number
    created_at?: string
    timestamp?: string
    _catalog_file?: string
    _trust_level?: string
}

interface DiscoveredCatalogReview {
    mode: 'single' | 'all'
    tapeLabel: string
    trustLevel?: string
    verificationMessage?: string
    discoveryToken?: string
    catalogs: CatalogEntry[]
    librarySummary?: {
        tapes_scanned: number
        catalogs_found: number
        backup_sets: number
        total_files: number
        total_bytes: number
        trust_summary?: { trusted: number; partial: number; untrusted: number }
    }
}

export default function CatalogRebuildWizard({ isOpen, onClose, tapes = [] }: CatalogRebuildWizardProps) {
    const { isDemoMode } = useDemoMode()
    const [step, setStep] = useState<WizardStep>('source')
    const [selectedTape, setSelectedTape] = useState('')
    const [scanMode, setScanMode] = useState<'single' | 'all'>('single')
    const [isScanning, setIsScanning] = useState(false)
    const [scanResult, setScanResult] = useState<DiscoveredCatalogReview | null>(null)
    const [isRebuilding, setIsRebuilding] = useState(false)
    const [importedFilesCount, setImportedFilesCount] = useState<number | null>(null)
    const [error, setError] = useState('')

    const eligibleTapes = tapes.filter((t) => isEligibleDataTape(t, 'recovery'))

    const steps: WizardStep[] = ['source', 'scan', 'review', 'rebuild', 'success']
    const currentStepIndex = steps.indexOf(step)
    const progress = ((currentStepIndex + 1) / steps.length) * 100

    const resetWizard = () => {
        setStep('source')
        setSelectedTape('')
        setScanMode('single')
        setIsScanning(false)
        setScanResult(null)
        setIsRebuilding(false)
        setImportedFilesCount(null)
        setError('')
    }

    const handleClose = () => {
        if (isScanning || isRebuilding) return
        resetWizard()
        onClose()
    }

    const startScan = async () => {
        if (scanMode === 'single' && !selectedTape) return
        if (scanMode === 'all' && !isDemoMode && eligibleTapes.length === 0) {
            setError('No eligible data tapes available to scan')
            return
        }

        setStep('scan')
        setIsScanning(true)
        setError('')

        if (isDemoMode) {
            await new Promise((r) => setTimeout(r, 400))
            setIsScanning(false)
            setScanResult({
                mode: scanMode,
                tapeLabel: selectedTape || 'DEMO-LIBRARY',
                trustLevel: 'trusted',
                verificationMessage: 'Verified demo catalog',
                catalogs: [
                    {
                        job_id: 1,
                        backup_set_id: 'set-demo-01',
                        created_at: '2026-12-15T10:00:00Z',
                        total_files: 15420,
                        total_bytes: 1024 * 1024 * 1024,
                        _trust_level: 'trusted',
                    },
                ],
            })
            setStep('review')
            return
        }

        try {
            if (scanMode === 'all') {
                const res = await api.rebuildCatalog({ scan_all: true })
                if (!res.success || !res.data) {
                    throw new Error(res.error || 'Library catalog scan failed')
                }
                const summary = res.data.summary ?? {
                    tapes_scanned: res.data.tapes_scanned ?? eligibleTapes.length,
                    catalogs_found: res.data.catalogs_found ?? 0,
                    backup_sets: res.data.backup_sets ?? 0,
                    total_files: res.data.total_files ?? 0,
                    total_bytes: res.data.total_bytes ?? 0,
                    trust_summary: res.data.trust_summary,
                }
                const token = res.data.discovery_token ?? (res.data.summary as { discovery_token?: string } | undefined)?.discovery_token
                if (!token) {
                    throw new Error('Library rebuild did not return a discovery token')
                }
                setScanResult({
                    mode: 'all',
                    tapeLabel: `Library Scan (${summary.tapes_scanned} Tapes)`,
                    discoveryToken: token,
                    catalogs: [],
                    librarySummary: summary,
                })
                setStep('review')
            } else {
                const res = await api.scanTapeForCatalog(selectedTape)
                if (!res.success || !res.data) {
                    throw new Error(res.error || 'Tape catalog scan failed')
                }
                const catalogs = res.data.catalogs && res.data.catalogs.length > 0
                    ? res.data.catalogs
                    : (res.data.catalog ? [res.data.catalog] : [])
                const token = res.data.discovery_token
                if (!token) {
                    throw new Error('Tape scan did not return a discovery token')
                }
                setScanResult({
                    mode: 'single',
                    tapeLabel: selectedTape,
                    trustLevel: res.data.trust_level,
                    verificationMessage: res.data.verification_message,
                    discoveryToken: token,
                    catalogs,
                })
                setStep('review')
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Scan failed')
            setStep('source')
        } finally {
            setIsScanning(false)
        }
    }

    const startImport = async () => {
        setStep('rebuild')
        setIsRebuilding(true)
        setError('')

        if (isDemoMode) {
            await new Promise((r) => setTimeout(r, 400))
            setImportedFilesCount(15420)
            setIsRebuilding(false)
            setStep('success')
            return
        }

        try {
            if (!scanResult?.discoveryToken) {
                throw new Error('Missing or stale discovery token; scan again before importing')
            }
            const res = await api.importScannedCatalog(scanResult.discoveryToken)
            if (!res.success || !res.data) {
                throw new Error(res.error || 'Failed to import scanned catalogs')
            }
            setImportedFilesCount(res.data.files_imported ?? 0)
            setStep('success')
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Import failed')
            setStep('review')
        } finally {
            setIsRebuilding(false)
        }
    }

    if (!isOpen) return null

    const canImport = Boolean(
        scanResult &&
        (isDemoMode || Boolean(scanResult.discoveryToken)) &&
        ((scanResult.mode === 'single' && scanResult.catalogs.length > 0) ||
            (scanResult.mode === 'all' && (scanResult.librarySummary?.catalogs_found ?? 0) > 0))
    )

    return (
        <Modal
            isOpen={isOpen}
            onClose={handleClose}
            titleId="catalog-rebuild-title"
            closeOnBackdrop={!isScanning && !isRebuilding}
            closeOnEscape={!isScanning && !isRebuilding}
            panelClassName="w-full max-w-2xl bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden"
        >
                <div className="h-1 bg-[#27272a]">
                    <div className="h-full bg-primary transition-all duration-300" style={{ width: `${progress}%` }} />
                </div>

                <div className="flex items-center justify-between px-6 py-4 border-b border-[#27272a]">
                    <div className="flex items-center gap-3">
                        <AppIcon name="medical_services" className="text-primary text-lg" />
                        <div>
                            <h2 id="catalog-rebuild-title" className="text-sm font-bold text-white uppercase tracking-wider">Catalog Rebuild Wizard</h2>
                            <p className="text-[10px] text-[#a1a1aa] font-mono uppercase">Step {currentStepIndex + 1} of {steps.length}</p>
                        </div>
                    </div>
                    {!isScanning && !isRebuilding && (
                        <button type="button" onClick={handleClose} aria-label="Close catalog rebuild wizard" className="text-[#a1a1aa] hover:text-white transition-colors">
                            <AppIcon name="close" className="text-lg" />
                        </button>
                    )}
                </div>

                <div className="p-6 min-h-[320px] max-h-[70vh] overflow-y-auto custom-scrollbar">
                    {error && (
                        <div role="alert" className="mb-4 p-3 rounded bg-destructive/10 border border-destructive/30 text-destructive-text text-xs">
                            {error}
                        </div>
                    )}

                    {step === 'source' && (
                        <div className="space-y-4">
                            <div className="text-center mb-6">
                                <h3 className="text-lg font-semibold text-white">Select Scan Scope</h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">Scan embedded catalog manifests from verified LTFS data cartridges</p>
                            </div>
                            <div className="flex gap-4 mb-6">
                                <button
                                    type="button"
                                    onClick={() => setScanMode('single')}
                                    className={cn(
                                        "flex-1 p-4 rounded border transition-all text-left",
                                        scanMode === 'single' ? "bg-primary/5 border-primary shadow-[0_0_15px_rgba(25,230,100,0.1)]" : "bg-black/20 border-[#27272a] hover:border-[#3f3f46]"
                                    )}
                                >
                                    <div className="flex items-center gap-2 mb-1">
                                        <div className={cn("size-2 rounded-full", scanMode === 'single' ? "bg-primary" : "bg-[#3f3f46]")} />
                                        <span className="text-xs font-bold text-white uppercase tracking-wider">Single Tape</span>
                                    </div>
                                    <p className="text-[11px] text-[#a1a1aa]">Scan a specific data cartridge.</p>
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setScanMode('all')}
                                    className={cn(
                                        "flex-1 p-4 rounded border transition-all text-left",
                                        scanMode === 'all' ? "bg-primary/5 border-primary shadow-[0_0_15px_rgba(25,230,100,0.1)]" : "bg-black/20 border-[#27272a] hover:border-[#3f3f46]"
                                    )}
                                >
                                    <div className="flex items-center gap-2 mb-1">
                                        <div className={cn("size-2 rounded-full", scanMode === 'all' ? "bg-primary" : "bg-[#3f3f46]")} />
                                        <span className="text-xs font-bold text-white uppercase tracking-wider">Full Library</span>
                                    </div>
                                    <p className="text-[11px] text-[#a1a1aa]">Scan all eligible data cartridges in slots.</p>
                                </button>
                            </div>

                            {scanMode === 'single' && (
                                <div className="space-y-2">
                                    <label htmlFor="rebuild-tape-select" className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">
                                        Data Tape Barcode
                                    </label>
                                    <select
                                        id="rebuild-tape-select"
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

                            {scanMode === 'all' && (
                                <div className="p-4 bg-primary/5 border border-primary/20 rounded">
                                    <div className="text-xs font-bold text-white uppercase mb-2">Library Scan Scope</div>
                                    <div className="flex justify-between items-center text-[11px] text-[#a1a1aa]">
                                        <span>Eligible Data Cartridges:</span>
                                        <span className="text-white font-mono">{eligibleTapes.length}</span>
                                    </div>
                                </div>
                            )}

                            <div className="p-4 bg-amber-500/5 border border-amber-500/20 rounded text-amber-300 text-xs mt-4">
                                <div className="flex items-center gap-2 font-bold mb-1 uppercase tracking-wider text-[10px]">
                                    <AppIcon name="warning" className="text-sm" />
                                    Drive Reservation Notice
                                </div>
                                Reading embedded LTFS catalogs locks Drive 0 for the duration of the scan. Cleaning tapes and empty drive slots are excluded automatically.
                            </div>
                        </div>
                    )}

                    {step === 'scan' && (
                        <div className="flex flex-col items-center justify-center h-full py-12 space-y-6">
                            <AppIcon name="sync" className="text-5xl text-primary animate-spin" />
                            <div className="text-center">
                                <h3 className="text-lg font-bold text-white">Scanning Cartridge{scanMode === 'all' ? 's' : ''}...</h3>
                                <p className="text-xs text-[#a1a1aa] font-mono mt-2">
                                    {scanMode === 'all' ? 'Reading LTFS catalog manifests across eligible library media' : `Mounting ${selectedTape} and verifying embedded catalogs`}
                                </p>
                            </div>
                        </div>
                    )}

                    {step === 'review' && scanResult && (
                        <div className="space-y-4">
                            <div className="text-center mb-4">
                                <h3 className="text-lg font-semibold text-white">Scan Complete</h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">
                                    {scanResult.verificationMessage || 'Review discovered catalog entries before importing into the appliance database'}
                                </p>
                            </div>

                            <div className="bg-[#09090b] border border-[#27272a] rounded-lg p-4 space-y-3">
                                <div className="flex justify-between items-center border-b border-[#27272a] pb-2">
                                    <span className="text-[10px] text-[#a1a1aa] uppercase tracking-wider">Scope</span>
                                    <div className="flex items-center gap-2">
                                        {scanResult.trustLevel && (
                                            <span className={cn(
                                                'px-2 py-0.5 rounded text-[10px] font-mono uppercase',
                                                scanResult.trustLevel === 'trusted' ? 'bg-primary/15 text-primary' : 'bg-amber-500/15 text-amber-300'
                                            )}>
                                                {scanResult.trustLevel}
                                            </span>
                                        )}
                                        <span className="text-sm font-mono text-white font-bold">{scanResult.tapeLabel}</span>
                                    </div>
                                </div>

                                {scanResult.librarySummary ? (
                                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-center">
                                        <div className="bg-[#18181b] p-3 rounded border border-[#27272a]">
                                            <div className="text-[10px] text-[#a1a1aa] uppercase">Tapes</div>
                                            <div className="text-sm font-mono text-white font-bold">{scanResult.librarySummary.tapes_scanned}</div>
                                        </div>
                                        <div className="bg-[#18181b] p-3 rounded border border-[#27272a]">
                                            <div className="text-[10px] text-[#a1a1aa] uppercase">Catalogs</div>
                                            <div className="text-sm font-mono text-white font-bold">{scanResult.librarySummary.catalogs_found}</div>
                                        </div>
                                        <div className="bg-[#18181b] p-3 rounded border border-[#27272a]">
                                            <div className="text-[10px] text-[#a1a1aa] uppercase">Files</div>
                                            <div className="text-sm font-mono text-primary font-bold">{scanResult.librarySummary.total_files}</div>
                                        </div>
                                        <div className="bg-[#18181b] p-3 rounded border border-[#27272a]">
                                            <div className="text-[10px] text-[#a1a1aa] uppercase">Bytes</div>
                                            <div className="text-sm font-mono text-white font-bold">{formatStorageBytes(scanResult.librarySummary.total_bytes || 0)}</div>
                                        </div>
                                    </div>
                                ) : (
                                    <div className="space-y-2">
                                        {scanResult.catalogs.length === 0 ? (
                                            <div className="text-xs text-[#a1a1aa] py-4 text-center">No catalogs found on {scanResult.tapeLabel}.</div>
                                        ) : (
                                            scanResult.catalogs.map((cat: CatalogEntry, i: number) => {
                                                const filesCount = cat.total_files ?? cat.files?.length ?? 0
                                                const bytesCount = cat.total_bytes ?? 0
                                                const createdAt = cat.created_at || cat.timestamp || ''
                                                return (
                                                    <div key={i} className="flex justify-between items-center gap-3 bg-[#18181b] p-3 rounded border border-[#27272a]">
                                                        <div className="min-w-0">
                                                            <div className="text-xs font-bold text-white uppercase font-mono truncate">
                                                                JOB-{cat.job_id ?? i} · Set {cat.backup_set_id || 'Unknown'}
                                                            </div>
                                                            <div className="text-[10px] text-[#a1a1aa]">
                                                                {createdAt ? formatLocalTimestamp(createdAt) : cat._catalog_file || 'Embedded Catalog'}
                                                                {cat._trust_level ? ` · Trust: ${cat._trust_level}` : ''}
                                                            </div>
                                                        </div>
                                                        <div className="text-right shrink-0">
                                                            <div className="text-xs font-mono text-primary">{formatStorageBytes(bytesCount)}</div>
                                                            <div className="text-[10px] text-[#a1a1aa]">{filesCount} files</div>
                                                        </div>
                                                    </div>
                                                )
                                            })
                                        )}
                                    </div>
                                )}
                            </div>
                        </div>
                    )}

                    {step === 'rebuild' && (
                        <div className="flex flex-col items-center justify-center h-full py-12 space-y-6">
                            <AppIcon name="sync" className="text-5xl text-primary animate-spin" />
                            <div className="text-center">
                                <h3 className="text-lg font-bold text-white">Importing Discovered Catalogs...</h3>
                                <p className="text-xs text-[#a1a1aa] font-mono mt-2">Writing verified metadata records into appliance catalog DB</p>
                            </div>
                        </div>
                    )}

                    {step === 'success' && (
                        <div className="flex flex-col items-center justify-center h-full py-12 space-y-6">
                            <div className="size-20 rounded-full bg-primary/10 flex items-center justify-center border border-primary/20">
                                <AppIcon name="check_circle" className="text-5xl text-primary" />
                            </div>
                            <div className="text-center">
                                <h3 className="text-xl font-bold text-white">Rebuild Complete</h3>
                                <p className="text-sm text-[#a1a1aa] mt-2">
                                    Imported {importedFilesCount ?? 0} file{(importedFilesCount ?? 0) === 1 ? '' : 's'} into the catalog database.
                                </p>
                            </div>
                        </div>
                    )}
                </div>

                <div className="flex items-center justify-between px-6 py-4 border-t border-[#27272a] bg-[#09090b]">
                    {step !== 'scan' && step !== 'rebuild' && step !== 'success' && (
                        <button type="button" onClick={handleClose} className="px-4 py-2 text-[#a1a1aa] hover:text-white text-xs font-bold uppercase tracking-wider transition-colors">
                            Cancel
                        </button>
                    )}
                    <div className="flex gap-2 ml-auto">
                        {step === 'source' && (
                            <button
                                type="button"
                                onClick={() => void startScan()}
                                disabled={scanMode === 'single' ? !selectedTape : (!isDemoMode && eligibleTapes.length === 0)}
                                className={cn(
                                    "px-6 py-2 bg-primary hover:bg-green-400 text-black text-xs font-bold uppercase tracking-wider rounded transition-all",
                                    (scanMode === 'single' ? !selectedTape : (!isDemoMode && eligibleTapes.length === 0)) && "opacity-50 cursor-not-allowed"
                                )}
                            >
                                {scanMode === 'all' ? 'Start Library Scan' : 'Start Scan'}
                            </button>
                        )}
                        {step === 'review' && (
                            <button
                                type="button"
                                onClick={() => void startImport()}
                                disabled={!canImport}
                                className="px-6 py-2 bg-primary hover:bg-green-400 text-black text-xs font-bold uppercase tracking-wider rounded transition-all disabled:opacity-50 disabled:cursor-not-allowed"
                            >
                                Import to Catalog
                            </button>
                        )}
                        {step === 'success' && (
                            <button
                                type="button"
                                onClick={handleClose}
                                className="px-6 py-2 bg-primary hover:bg-green-400 text-black text-xs font-bold uppercase tracking-wider rounded transition-all"
                            >
                                Close Wizard
                            </button>
                        )}
                    </div>
                </div>
        </Modal>
    )
}
