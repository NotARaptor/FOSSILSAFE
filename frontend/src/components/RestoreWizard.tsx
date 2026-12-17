import { useState, useEffect, useCallback, useRef } from "react"
import { cn } from "@/lib/utils"
import { api, type Tape, type CatalogFileRecord } from "@/lib/api"
import { getErrorMessage } from "@/lib/errors"
import { formatStorageBytes, formatLocalTimestamp } from "@/lib/format"
import { isCleaningTape, isPlaceholderTape } from "@/lib/media"
import {
    ArchiveRestore,
    X,
    CassetteTape,
    CheckSquare,
    Info,
    Key,
    ArrowLeft,
    ArrowRight
} from "lucide-react"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"

interface RestoreWizardProps {
    isOpen: boolean
    onClose: () => void
    onSuccess?: () => void
}

type WizardStep = 'SOURCE' | 'BROWSE' | 'DESTINATION' | 'CONFIRM'

export default function RestoreWizard({ isOpen, onClose, onSuccess }: RestoreWizardProps) {
    const [step, setStep] = useState<WizardStep>('SOURCE')
    const [tapes, setTapes] = useState<Tape[]>([])
    const [selectedTape, setSelectedTape] = useState<Tape | null>(null)
    const [selectedFileIds, setSelectedFileIds] = useState<number[]>([])
    const [destinationPath, setDestinationPath] = useState('/var/lib/fossilsafe/restore')
    const [simulationMode, setSimulationMode] = useState(false)
    const [allowOverwrite, setAllowOverwrite] = useState(false)
    const [isLoading, setIsLoading] = useState(false)
    const [error, setError] = useState('')
    const [hardwarePrompt, setHardwarePrompt] = useState<{ barcode: string, isOpen: boolean }>({ barcode: '', isOpen: false })
    const pollingIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null)

    // Browse step state
    const [searchQuery, setSearchQuery] = useState('')
    const [availableFiles, setAvailableFiles] = useState<Array<CatalogFileRecord & { file_mtime?: string; archived_at?: string }>>([])
    const [isFetchingFiles, setIsFetchingFiles] = useState(false)

    const stopPolling = useCallback(() => {
        if (pollingIntervalRef.current) {
            clearInterval(pollingIntervalRef.current)
            pollingIntervalRef.current = null
        }
    }, [])

    const fetchFiles = useCallback(async () => {
        if (!selectedTape) return
        setIsFetchingFiles(true)
        try {
            const res = await api.searchFiles({
                query: searchQuery,
                tape_barcode: selectedTape.barcode
            })
            if (res.success && res.data) {
                setAvailableFiles(res.data.files)
            }
        } catch (err) {
            console.error("Failed to fetch files", err)
        } finally {
            setIsFetchingFiles(false)
        }
    }, [selectedTape, searchQuery])

    const fetchTapes = useCallback(async () => {
        try {
            const res = await api.getTapes()
            if (res.success && res.data) {
                setTapes(res.data.tapes.filter(t => !isPlaceholderTape(t) && !isCleaningTape(t)))
            }
        } catch (err) {
            console.error("Failed to fetch tapes", err)
        }
    }, [])

    // Fetch tapes when wizard opens
    useEffect(() => {
        if (isOpen) {
            void fetchTapes()
        } else {
            setStep('SOURCE')
            setSelectedTape(null)
            setSelectedFileIds([])
            setAvailableFiles([])
            setSearchQuery('')
            setSimulationMode(false)
            setAllowOverwrite(false)
            setError('')
        }
        return () => stopPolling()
    }, [isOpen, fetchTapes, stopPolling])

    // Fetch files when entering Browse step
    useEffect(() => {
        if (step === 'BROWSE' && selectedTape) {
            void fetchFiles()
        }
    }, [step, selectedTape, fetchFiles])

    const startPollingForTape = (barcode: string) => {
        stopPolling()
        const interval = setInterval(async () => {
            const res = await api.getTapes()
            if (res.success && res.data) {
                const tape = res.data.tapes.find(t => t.barcode === barcode)
                if (tape && tape.status !== 'offline') {
                    // Tape found!
                    stopPolling()
                    setHardwarePrompt({ barcode: '', isOpen: false })
                    setTapes(res.data.tapes)
                    setSelectedTape(tape)
                }
            }
        }, 5000)
        pollingIntervalRef.current = interval
    }

    const handleNext = () => {
        if (step === 'SOURCE') setStep('BROWSE')
        else if (step === 'BROWSE') setStep('DESTINATION')
        else if (step === 'DESTINATION') setStep('CONFIRM')
    }

    const handleBack = () => {
        if (step === 'BROWSE') setStep('SOURCE')
        else if (step === 'DESTINATION') setStep('BROWSE')
        else if (step === 'CONFIRM') setStep('DESTINATION')
    }

    const selectedFileObjects = availableFiles.filter((f) => selectedFileIds.includes(Number(f.id)))
    const selectedBytes = selectedFileObjects.reduce((total, match) => {
        return total + Number(match?.file_size ?? match?.size ?? 0)
    }, 0)

    const formatApproxBytes = (bytes: number) => {
        if (!bytes) return `${selectedFileIds.length} selected file(s)`
        return formatStorageBytes(bytes)
    }

    const handleRestore = async () => {
        if (!selectedTape) return
        if (selectedFileIds.length === 0) {
            setError('Please select at least one file to restore')
            return
        }

        setIsLoading(true)
        setError('')

        try {
            const payloadFiles = selectedFileObjects.map((match) => ({
                id: Number(match.id),
                file_path: match.file_path_on_tape || match.file_path || '',
            }))

            const res = await api.initiateRestore({
                files: payloadFiles,
                destination: destinationPath,
                tape_barcode: selectedTape.barcode,
                restoreType: 'file',
                confirm: true,
                overwrite: allowOverwrite,
                simulation_mode: simulationMode,
            })

            if (res.success) {
                onSuccess?.()
                onClose()
            } else {
                setError(res.error || 'Failed to start restore job')
            }
        } catch (err) {
            setError(getErrorMessage(err, 'An error occurred during restore initiation'))
        } finally {
            setIsLoading(false)
        }
    }

    return (
        <Modal
            isOpen={isOpen}
            onClose={onClose}
            ariaLabel="Restore Data Flow"
            className="z-[100]"
            panelClassName="w-full max-w-4xl bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden flex flex-col max-h-[90vh] sm:h-[600px]"
        >
                {/* Header */}
                <div className="px-6 sm:px-8 py-5 border-b border-[#27272a] flex items-center justify-between bg-[#18181b]/50">
                    <div className="flex items-center gap-3">
                        <ArchiveRestore className="text-primary size-5" />
                        <div>
                            <h2 className="text-sm font-bold text-white uppercase tracking-wider">Restore Data Flow</h2>
                            <p className="text-[10px] text-[#a1a1aa] font-mono uppercase">Media Retrieval Sequence</p>
                        </div>
                    </div>
                    <button type="button" aria-label="Close restore wizard" onClick={onClose} className="text-[#a1a1aa] hover:text-white transition-colors">
                        <X className="size-5" />
                    </button>
                </div>

                {/* Progress Bar */}
                <div className="h-1 w-full bg-black/40 flex">
                    <div className={cn("h-full bg-primary transition-all duration-500",
                        step === 'SOURCE' ? 'w-1/4' :
                            step === 'BROWSE' ? 'w-2/4' :
                                step === 'DESTINATION' ? 'w-3/4' : 'w-full'
                    )} />
                </div>

                {/* Content Area */}
                <div className="flex-1 overflow-hidden flex flex-col">
                    {step === 'SOURCE' && (
                        <div className="p-8 space-y-6 flex-1 overflow-y-auto">
                            <div className="space-y-2">
                                <h3 className="text-xs font-bold text-white uppercase tracking-widest">Select Source Medium</h3>
                                <p className="text-[10px] text-[#a1a1aa]">Identify the tape cartridge containing the required archive sets.</p>
                            </div>

                            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                {tapes.map((tape) => (
                                    <div
                                        key={tape.barcode}
                                        onClick={() => {
                                            if (tape.status === 'offline') {
                                                setHardwarePrompt({ barcode: tape.barcode, isOpen: true })
                                                startPollingForTape(tape.barcode)
                                            } else {
                                                setSelectedTape(tape)
                                            }
                                        }}
                                        className={cn(
                                            "p-4 rounded border cursor-pointer transition-all group relative",
                                            selectedTape?.barcode === tape.barcode
                                                ? "bg-primary/5 border-primary shadow-[0_0_15px_rgba(25,230,100,0.1)]"
                                                : tape.status === 'offline'
                                                    ? "bg-[#18181b] border-[#27272a] opacity-70 hover:opacity-100 hover:border-[#52525b]"
                                                    : "bg-black/20 border-[#27272a] hover:border-[#3f3f46]"
                                        )}
                                    >
                                        <div className="flex items-center gap-4">
                                            <CassetteTape className={cn(
                                                "size-8 transition-colors",
                                                selectedTape?.barcode === tape.barcode ? "text-primary" :
                                                    tape.status === 'offline' ? "text-[#52525b]" : "text-[#3f3f46] group-hover:text-[#a1a1aa]"
                                            )} />
                                            <div className="flex-1">
                                                <div className="flex items-center justify-between">
                                                    <div className="text-[11px] font-bold text-white font-mono">{tape.barcode}</div>
                                                    {tape.status === 'offline' && (
                                                        <span className="text-[9px] font-bold text-[#52525b] uppercase tracking-wider bg-[#27272a] px-1.5 py-0.5 rounded">Offline</span>
                                                    )}
                                                </div>
                                                <div className="text-[9px] text-[#a1a1aa] uppercase tracking-widest mt-0.5">{tape.alias || 'No Alias'}</div>
                                            </div>
                                        </div>
                                    </div>
                                ))}
                            </div>

                            {/* Hardware Guidance Modal */}
                            {hardwarePrompt.isOpen && (
                                <div className="absolute inset-0 z-50 bg-black/90 backdrop-blur-md flex flex-col items-center justify-center p-8 text-center animate-in fade-in">
                                    <div className="size-16 rounded-full bg-primary/10 flex items-center justify-center mb-6 animate-pulse">
                                        <CassetteTape className="size-8 text-primary" />
                                    </div>
                                    <h3 className="text-lg font-bold text-white uppercase tracking-widest mb-2">Insert Tape Required</h3>
                                    <p className="text-xs text-[#a1a1aa] max-w-sm mb-8 leading-relaxed">
                                        The selected archive volume <span className="text-white font-mono font-bold">{hardwarePrompt.barcode}</span> is currently offline.
                                        Please insert the cartridge into the mail slot or any available drive to continue.
                                    </p>

                                    <div className="flex items-center gap-2 mb-8 px-4 py-2 bg-[#18181b] rounded border border-[#27272a]">
                                        <div className="size-2 rounded-full bg-primary animate-ping"></div>
                                        <span className="text-[10px] font-mono text-primary uppercase">Scanning Library...</span>
                                    </div>

                                    <button
                                        onClick={() => {
                                            stopPolling()
                                            setHardwarePrompt({ barcode: '', isOpen: false })
                                        }}
                                        className="px-6 py-2 border border-[#27272a] hover:bg-[#27272a] text-[#a1a1aa] hover:text-white text-xs font-bold uppercase tracking-widest rounded transition-colors"
                                    >
                                        Cancel Detection
                                    </button>
                                </div>
                            )}
                        </div>
                    )}

                    {step === 'BROWSE' && (
                        <div className="p-8 space-y-6 flex-1 flex flex-col overflow-hidden">
                            <div className="space-y-2">
                                <h3 className="text-xs font-bold text-white uppercase tracking-widest">Browse Archive Contents</h3>
                                <p className="text-[10px] text-[#a1a1aa]">Select specific files or directories to restore from <span className="text-white font-mono">{selectedTape?.barcode}</span>.</p>
                            </div>

                            {/* Search Input */}
                            <div className="relative">
                                <AppIcon name="search" className="absolute left-3 top-1/2 -translate-y-1/2 text-[#a1a1aa] text-sm" />
                                <input
                                    type="text"
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-9 py-2 text-[11px] font-mono text-white focus:border-primary/50 outline-none transition-all"
                                    placeholder="Search files..."
                                    value={searchQuery}
                                    onChange={(e) => setSearchQuery(e.target.value)}
                                    onKeyDown={(e) => e.key === 'Enter' && fetchFiles()}
                                />
                            </div>

                            <div className="flex-1 bg-black/40 border border-[#27272a] rounded overflow-hidden flex flex-col">
                                {isFetchingFiles ? (
                                    <div className="flex-1 flex flex-col items-center justify-center p-4">
                                        <div className="size-4 border-2 border-primary border-t-transparent rounded-full animate-spin mb-2" />
                                        <p className="text-[10px] text-[#a1a1aa] font-mono">Indexing tape contents...</p>
                                    </div>
                                ) : availableFiles.length > 0 ? (
                                    <div className="flex-1 overflow-y-auto p-2 space-y-1">
                                        {availableFiles.map((file) => {
                                            const fid = Number(file.id)
                                            const isChecked = selectedFileIds.includes(fid)
                                            return (
                                            <button
                                                type="button"
                                                key={file.id}
                                                className={cn(
                                                    "w-full text-left flex items-center gap-3 p-2 rounded cursor-pointer transition-colors group",
                                                    isChecked
                                                        ? "bg-primary/10 text-white"
                                                        : "hover:bg-[#27272a] text-[#a1a1aa]"
                                                )}
                                                onClick={() => {
                                                    setSelectedFileIds((prev) =>
                                                        prev.includes(fid) ? prev.filter(x => x !== fid) : [...prev, fid]
                                                    )
                                                }}
                                            >
                                                <div className={cn(
                                                    "size-4 rounded-sm border flex items-center justify-center transition-all flex-shrink-0",
                                                    isChecked ? "bg-primary border-primary text-black" : "border-[#3f3f46] group-hover:border-[#52525b]"
                                                )}>
                                                    {isChecked && <CheckSquare className="size-3" />}
                                                </div>
                                                <div className="flex-1 min-w-0">
                                                    <div className="text-[10px] font-mono truncate">{file.file_path}</div>
                                                    <div className="flex items-center gap-3 mt-0.5 text-[10px] text-[#a1a1aa] font-mono">
                                                        <span>{formatStorageBytes(Number(file.file_size ?? 0))}</span>
                                                        <span>{formatLocalTimestamp(String(file.file_mtime || file.archived_at || ''), 'datetime')}</span>
                                                        {file.job_id != null && <span>JOB-{file.job_id}</span>}
                                                        <span>ID #{file.id}</span>
                                                    </div>
                                                </div>
                                            </button>
                                            )
                                        })}
                                    </div>
                                ) : (
                                    <div className="flex-1 flex flex-col items-center justify-center p-4 text-center">
                                        <AppIcon name="folder_off" className="text-[#27272a] text-3xl mb-2" />
                                        <p className="text-[10px] text-[#52525b] font-mono uppercase">No matching assets found</p>
                                    </div>
                                )}
                            </div>

                            <div className="flex justify-between items-center px-1">
                                <p className="text-[9px] text-[#52525b] font-mono uppercase tracking-wider">
                                    {selectedFileIds.length} Selected
                                </p>
                                <p className="text-[9px] text-[#52525b] font-mono uppercase tracking-wider">
                                    {availableFiles.length} Available (Limit 1000)
                                </p>
                            </div>
                        </div>
                    )}

                    {step === 'DESTINATION' && (
                        <div className="p-8 space-y-8 flex-1 overflow-y-auto">
                            <div className="space-y-2">
                                <h3 className="text-xs font-bold text-white uppercase tracking-widest">Deployment Destination</h3>
                                <p className="text-[10px] text-[#a1a1aa]">Specify the target directory for the restored data assets.</p>
                            </div>

                            <div className="space-y-4">
                                <div className="space-y-2">
                                    <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] px-1">Target Path</label>
                                    <input
                                        type="text"
                                        value={destinationPath}
                                        onChange={(e) => setDestinationPath(e.target.value)}
                                        className="w-full bg-black/60 border border-[#27272a] rounded px-4 py-3 text-xs font-mono text-white outline-none focus:border-primary/50 transition-all"
                                    />
                                </div>

                                <div className="space-y-3 p-4 rounded bg-black/40 border border-[#27272a]">
                                    <div className="flex items-center gap-3">
                                        <input
                                            type="checkbox"
                                            id="wizard-simulation-mode"
                                            checked={simulationMode}
                                            onChange={(e) => setSimulationMode(e.target.checked)}
                                            className="size-4 rounded border-[#27272a] bg-black/60 text-primary focus:ring-primary/50"
                                        />
                                        <label htmlFor="wizard-simulation-mode" className="text-xs font-bold text-white uppercase tracking-wider cursor-pointer">
                                            Simulation Mode (Verify without writing to destination)
                                        </label>
                                    </div>
                                    <div className="flex items-center gap-3">
                                        <input
                                            type="checkbox"
                                            id="wizard-overwrite-existing"
                                            checked={allowOverwrite}
                                            onChange={(e) => setAllowOverwrite(e.target.checked)}
                                            className="size-4 rounded border-[#27272a] bg-black/60 text-primary focus:ring-primary/50"
                                        />
                                        <label htmlFor="wizard-overwrite-existing" className="text-xs font-bold text-white uppercase tracking-wider cursor-pointer">
                                            Overwrite Existing Files at Destination
                                        </label>
                                    </div>
                                </div>

                                <div className="p-4 rounded bg-primary/5 border border-primary/20 flex gap-4 items-start">
                                    <Info className="text-primary size-3.5 mt-0.5" />
                                    <p className="text-[10px] text-[#a1a1aa] leading-relaxed">
                                        Data will be restored with original permissions. Ensure the target filesystem has sufficient capacity for approx. <span className="text-white">{formatApproxBytes(selectedBytes)}</span>.
                                    </p>
                                </div>
                            </div>
                        </div>
                    )}

                    {step === 'CONFIRM' && (
                        <div className="p-8 space-y-8 flex-1 overflow-y-auto">
                            <div className="space-y-2 text-center pb-4">
                                <h3 className="text-xs font-bold text-white uppercase tracking-widest">Mission Confirmation</h3>
                                <p className="text-[10px] text-[#a1a1aa]">Verify the retrieval parameters before initiating extraction.</p>
                            </div>

                            <div className="max-w-md mx-auto space-y-4">
                                <div className="bg-[#09090b] border border-[#27272a] rounded overflow-hidden">
                                    <div className="px-4 py-3 bg-[#18181b] border-b border-[#27272a] flex justify-between items-center">
                                        <span className="text-[8px] font-bold text-[#a1a1aa] uppercase tracking-widest">Parameter</span>
                                        <span className="text-[8px] font-bold text-[#a1a1aa] uppercase tracking-widest">Value</span>
                                    </div>
                                    <div className="p-4 space-y-4">
                                        <div className="flex justify-between items-center">
                                            <span className="text-[10px] text-[#a1a1aa] uppercase font-bold tracking-widest">Execution Mode</span>
                                            <span className="text-[11px] text-white font-mono">
                                                {simulationMode ? 'Simulation (No Disk Writes)' : 'Live Restore (Writes to Disk)'}
                                            </span>
                                        </div>
                                        <div className="flex justify-between items-center">
                                            <span className="text-[10px] text-[#a1a1aa] uppercase font-bold tracking-widest">Source Volume</span>
                                            <span className="text-[11px] text-white font-mono">{selectedTape?.barcode}</span>
                                        </div>
                                        <div className="flex justify-between items-center gap-4">
                                            <span className="text-[10px] text-[#a1a1aa] uppercase font-bold tracking-widest">Deployment Target</span>
                                            <span className="text-[11px] text-white font-mono break-all text-right">{destinationPath}</span>
                                        </div>
                                        <div className="flex justify-between items-center">
                                            <span className="text-[10px] text-[#a1a1aa] uppercase font-bold tracking-widest">Conflict Policy</span>
                                            <span className="text-[11px] text-white font-mono">{allowOverwrite ? 'Overwrite existing' : 'Preserve existing'}</span>
                                        </div>
                                        <div className="flex justify-between items-center">
                                            <span className="text-[10px] text-[#a1a1aa] uppercase font-bold tracking-widest">Asset Count</span>
                                            <span className="text-[11px] text-white font-mono">{selectedFileIds.length} Selections ({formatApproxBytes(selectedBytes)})</span>
                                        </div>
                                    </div>

                                    {/* Encryption Warning */}
                                    <div className="px-4 py-3 bg-blue-500/5 border-t border-blue-500/10 flex gap-3">
                                        <Key className="text-blue-400 size-3.5 mt-0.5" />
                                        <p className="text-[10px] text-blue-400/80 leading-relaxed font-medium">
                                            If the source media is encrypted, ensure the matching <span className="text-white font-mono bg-blue-500/20 px-1 rounded">credential_key.bin</span> is present in the system keystore.
                                        </p>
                                    </div>
                                </div>
                            </div>

                            {error && (
                                <div className="p-3 bg-destructive/10 border border-destructive/20 text-destructive text-[10px] font-mono text-center rounded">
                                    {error}
                                </div>
                            )}
                        </div>
                    )}
                </div>

                {/* Footer */}
                <div className="px-8 py-6 bg-[#09090b]/50 border-t border-[#27272a] flex justify-between items-center">
                    <button
                        onClick={step === 'SOURCE' ? onClose : handleBack}
                        className="px-6 py-2.5 text-[#a1a1aa] hover:text-white text-[10px] font-bold uppercase tracking-widest transition-colors flex items-center gap-2"
                    >
                        {step === 'SOURCE' ? <X className="size-3.5" /> : <ArrowLeft className="size-3.5" />}
                        {step === 'SOURCE' ? 'Abort' : 'Previous Phase'}
                    </button>

                    <button
                        type="button"
                        onClick={step === 'CONFIRM' ? handleRestore : handleNext}
                        disabled={isLoading || (step === 'SOURCE' && !selectedTape) || (step === 'BROWSE' && selectedFileIds.length === 0) || (step === 'CONFIRM' && selectedFileIds.length === 0)}
                        className={cn(
                            "px-8 py-2.5 bg-primary hover:bg-green-400 text-black text-[10px] font-bold uppercase tracking-widest rounded transition-all flex items-center gap-2",
                            (isLoading || (step === 'SOURCE' && !selectedTape) || (step === 'BROWSE' && selectedFileIds.length === 0) || (step === 'CONFIRM' && selectedFileIds.length === 0)) && "opacity-50 cursor-not-allowed"
                        )}
                    >
                        {isLoading ? 'Processing...' : step === 'CONFIRM' ? (simulationMode ? 'Run Simulation' : 'Initiate Restore') : 'Proceed to Next Phase'}
                        {!isLoading && <ArrowRight className="size-3.5" />}
                    </button>
                </div>
        </Modal>
    )
}
