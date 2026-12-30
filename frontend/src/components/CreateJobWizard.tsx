import { useState, useEffect, useCallback } from "react"
import { Link } from "react-router-dom"

import { cn, format_bytes } from "@/lib/utils"
import { api, type Tape, type SourceItem, type CatalogFileRecord } from "@/lib/api"
import { getErrorMessage } from "@/lib/errors"
import { useDemoMode } from "@/lib/demoModeData"
import { isEligibleDataTape, validateTapeForOperation } from "@/lib/media"
import BrowserUploadStep from "./BrowserUploadStep"
import { TapeSelect } from "./TapeSelect"
import { AppIcon } from "./ui/AppIcon"
import { Modal } from "./ui/Modal"
import ConfirmationModal from "./ui/ConfirmationModal"

type JobType = 'archive' | 'backup' | 'restore' | 'verify'
type WizardStep = 'type' | 'source' | 'destination' | 'hooks' | 'preflight' | 'confirm'
interface CreateJobWizardProps {
    isOpen: boolean
    onClose: () => void
    onSuccess?: (jobId: number) => void
    tapes?: Tape[]
}

const JOB_TYPES: Array<{ id: JobType; label: string; icon: string; description: string; detail: string; risk: 'low' | 'retention' | 'neutral' }> = [
    {
        id: 'archive',
        label: 'Archive (Verified Retention)',
        icon: 'inventory_2',
        description: 'Archive & verify on tape (Source retained)',
        detail: 'Copies data to tape with mandatory post-write verification. Unlike a Move operation (not active in this release), automatic source deletion is disabled for safety because concurrent writes or file replacements cannot be ruled out; verified files remain on source storage with retention warnings for manual cleanup.',
        risk: 'retention'
    },
    {
        id: 'backup',
        label: 'Backup (Copy)',
        icon: 'backup',
        description: 'Copy data to tape (Keep source)',
        detail: 'COPIES data to tape. FILES REMAIN on source. Use for daily protection and disaster recovery.',
        risk: 'low'
    },
    {
        id: 'restore',
        label: 'Restore',
        icon: 'settings_backup_restore',
        description: 'Recover data from tape to disk',
        detail: 'Restores selected files or full tapes back to a specified disk location.',
        risk: 'neutral'
    },
    {
        id: 'verify',
        label: 'Verify',
        icon: 'verified',
        description: 'Check tape integrity',
        detail: 'Scans tape contents to ensure data is readable and checksums match the catalog.',
        risk: 'neutral'
    },
]

interface PreflightResults {
    result?: {
        valid?: boolean
        errors?: string[]
        message?: string
        estimates?: {
            sufficient_tapes?: boolean
            available_tapes?: number
            tapes_needed_compressed?: number
            total_size?: number
            total_bytes?: number
            detected_generation?: string
        }
    }
    passed?: boolean
    errors?: string[]
    warnings?: string[]
    estimated_size?: number
    estimated_files?: number
    tape_capacity_bytes?: number
    tape_free_bytes?: number
}

interface HookItem {
    id?: number | string
    name: string
    command?: string
    [key: string]: unknown
}

interface CapacityValidationResult {
    sufficient?: boolean
    total_available?: number
    shortage?: number
    fits?: boolean
    required_bytes?: number
    available_bytes?: number
    message?: string
}

export default function CreateJobWizard({ isOpen, onClose, onSuccess, tapes = [] }: CreateJobWizardProps) {
    const [step, setStep] = useState<WizardStep>('type')
    const [jobType, setJobType] = useState<JobType | null>(null)
    const [sourcePath, setSourcePath] = useState('')
    const [selectedSourceId, setSelectedSourceId] = useState<string | number | null>(null)
    const [sourceTab, setSourceTab] = useState<'managed' | 'manual' | 'upload'>('managed')
    const [uploadGroupId, setUploadGroupId] = useState('')
    const [sources, setSources] = useState<SourceItem[]>([])
    const [selectedTape, setSelectedTape] = useState('')
    const [compression, setCompression] = useState(true)
    const [encryption, setEncryption] = useState<'none' | 'software' | 'hardware'>('none')
    const [encryptionPassword, setEncryptionPassword] = useState('')
    const [bandwidthLimit, setBandwidthLimit] = useState('')
    const [isLoading, setIsLoading] = useState(false)
    const [error, setError] = useState('')
    const [statusNotice, setStatusNotice] = useState('')
    const [formatConfirmBarcode, setFormatConfirmBarcode] = useState<string | null>(null)
    const [confirmArchive, setConfirmArchive] = useState(false)
    const [preflightResults, setPreflightResults] = useState<PreflightResults | null>(null)
    const [isPreflighting, setIsPreflighting] = useState(false)
    const [availableHooks, setAvailableHooks] = useState<{ pre: HookItem[], post: HookItem[] }>({ pre: [], post: [] })
    const [preHook, setPreHook] = useState('')
    const [postHook, setPostHook] = useState('')
    const [estimatedSize, setEstimatedSize] = useState<number | null>(null)
    const [capacityResult, setCapacityResult] = useState<CapacityValidationResult | null>(null)
    const [isValidatingCapacity, setIsValidatingCapacity] = useState(false)
    const { isDemoMode } = useDemoMode()

    // Fetch sources when wizard opens
    useEffect(() => {
        if (isOpen) {
            setUploadGroupId(Math.random().toString(36).substring(7))
            if (isDemoMode) {
                setSources([
                    {
                        id: 1,
                        name: 'Production Share',
                        type: 'smb',
                        config: { path: '//nas-01/production' }
                    },
                    {
                        id: 2,
                        name: 'Media Assets',
                        type: 's3',
                        config: { bucket: 'corporate-media-assets' }
                    }
                ])
            } else {
                api.getSources().then(res => {
                    if (res.success && res.data) {
                        setSources(res.data.sources)
                    }
                })
            }
        }
    }, [isOpen, isDemoMode])

    // Estimate size when sourcePath changes (with debounce)
    useEffect(() => {
        if (!sourcePath || jobType === 'restore' || jobType === 'verify') {
            setEstimatedSize(null)
            return
        }

        const timer = setTimeout(async () => {
            try {
                const res = await api.estimatePathSize(sourcePath)
                if (res.success && res.data) {
                    setEstimatedSize(res.data.total_size)
                }
            } catch (e) {
                console.error("Failed to estimate size", e)
            }
        }, 1000)

        return () => clearTimeout(timer)
    }, [sourcePath, jobType])

    // Check capacity when estimatedSize or selectedTape changes
    useEffect(() => {
        if (estimatedSize === null || !selectedTape || jobType === 'restore' || jobType === 'verify') {
            setCapacityResult(null)
            return
        }

        const runCheck = async () => {
            setIsValidatingCapacity(true)
            try {
                const res = await api.checkTapeCapacity(estimatedSize, [selectedTape])
                if (res.success && res.data) {
                    setCapacityResult(res.data.result)
                }
            } catch (e) {
                console.error("Failed to check capacity", e)
            } finally {
                setIsValidatingCapacity(false)
            }
        }

        runCheck()
    }, [estimatedSize, selectedTape, jobType])

    const steps: WizardStep[] = jobType === 'verify'
        ? ['type', 'source', 'confirm']
        : jobType === 'restore'
            ? ['type', 'source', 'destination', 'confirm']
            : ['type', 'source', 'destination', 'hooks', 'preflight', 'confirm']
    const currentStepIndex = Math.max(0, steps.indexOf(step))
    const progress = ((currentStepIndex + 1) / steps.length) * 100

    const resetOperationState = useCallback(() => {
        setSourcePath('')
        setSelectedSourceId(null)
        setSourceTab('managed')
        setSelectedTape('')
        setCompression(true)
        setEncryption('none')
        setEncryptionPassword('')
        setBandwidthLimit('')
        setConfirmArchive(false)
        setPreflightResults(null)
        setIsPreflighting(false)
        setPreHook('')
        setPostHook('')
        setEstimatedSize(null)
        setCapacityResult(null)
        setError('')
    }, [])

    const resetWizard = useCallback(() => {
        setStep('type')
        setJobType(null)
        resetOperationState()
    }, [resetOperationState])

    const handleSelectJobType = (nextType: JobType) => {
        if (jobType !== nextType) {
            resetOperationState()
        }
        setJobType(nextType)
    }

    useEffect(() => {
        if (!isOpen) {
            queueMicrotask(() => resetWizard())
        }
    }, [isOpen, resetWizard])

    const handleClose = () => {
        resetWizard()
        onClose()
    }

    const manualTapeError = (jobType === 'restore' || jobType === 'verify') && selectedTape.trim()
        ? validateTapeForOperation(selectedTape, tapes, 'read')
        : (jobType === 'backup' || jobType === 'archive') && step === 'destination' && selectedTape.trim()
            ? validateTapeForOperation(selectedTape, tapes, 'write')
            : null

    const canProceed = (): boolean => {
        switch (step) {
            case 'type': return jobType !== null
            case 'source':
                if (jobType === 'restore' || jobType === 'verify') {
                    return selectedTape.trim().length > 0 && !manualTapeError
                }
                return sourcePath.trim().length > 0
            case 'destination':
                if (jobType === 'restore') return sourcePath.trim().length > 0
                if (jobType === 'verify') return false
                return selectedTape.trim().length > 0 && !manualTapeError
            case 'hooks':
                return true
            case 'preflight':
                return preflightResults !== null
            case 'confirm':
                if (jobType === 'verify') return selectedTape.trim().length > 0 && !manualTapeError
                if (jobType === 'restore') return selectedTape.trim().length > 0 && sourcePath.trim().length > 0 && !manualTapeError
                if (encryption === 'software' && !encryptionPassword) return false
                return jobType === 'archive' ? confirmArchive : true
            default: return false
        }
    }

    const handleNextStep = async () => {
        if (step === 'source' && (jobType === 'backup' || jobType === 'archive')) {
            // Run Source Validation
            setIsLoading(true)
            setError('')
            try {
                // Use dry-run as a lightweight pre-flight for source validation
                const res = await api.runPreflight({
                    source_path: sourcePath,
                    job_type: jobType
                })

                if (!res.success) {
                    throw new Error(res.error || "Failed to validate source")
                }

                if (res.data && res.data.result) {
                    if (!res.data.result.valid) {
                        const errorMsg = res.data.result.errors?.length 
                            ? res.data.result.errors.join(", ") 
                            : res.data.result.message || "Invalid source configuration";
                        throw new Error(errorMsg)
                    }
                }

                handleChangeStep(1)
            } catch (e: unknown) {
                setError(getErrorMessage(e, "Failed to validate source"))
            } finally {
                setIsLoading(false)
            }
        } else if (step === 'destination' && (jobType === 'backup' || jobType === 'archive')) {
            // Fetch hooks before moving to hooks step
            handleFetchHooks()
        } else if (step === 'hooks') {
            // Run Dry Run / Preflight
            handleRunPreflight()
        } else if (step === 'source' && jobType === 'verify') {
            if (manualTapeError) {
                setError(manualTapeError)
                return
            }
            setStep('confirm')
        } else if (step === 'source' && jobType === 'restore') {
            if (manualTapeError) {
                setError(manualTapeError)
                return
            }
            handleChangeStep(1)
        } else {
            handleChangeStep(1)
        }
    }

    const handleFetchHooks = async () => {
        setIsLoading(true)
        try {
            const res = await api.getHooks()
            if (res.success && res.data) {
                setAvailableHooks(res.data)
                setStep('hooks')
            } else {
                setStep('hooks') // Still proceed even if fetch fails
            }
        } catch {
            setStep('hooks')
        } finally {
            setIsLoading(false)
        }
    }

    const handleRunPreflight = async () => {
        setIsPreflighting(true)
        setError('')
        setPreflightResults(null)
        try {
            const res = await api.runDryRun({
                source_id: selectedSourceId?.toString(),
                source_path: sourcePath,
                tape_barcode: selectedTape,
                compression: compression ? 'zstd' : 'none',
                pre_job_hook: preHook,
                post_job_hook: postHook
            })

            if (res.success && res.data) {
                setPreflightResults(res.data)
                setStep('preflight')
            } else {
                throw new Error(res.error || "Preflight failed")
            }
        } catch (e: unknown) {
            setError(getErrorMessage(e, "Preflight failed"))
        } finally {
            setIsPreflighting(false)
        }
    }

    const handleChangeStep = (direction: number) => {
        setError('')
        const idx = steps.indexOf(step)
        const newIdx = idx + direction
        if (newIdx >= 0 && newIdx < steps.length) {
            const targetStep = steps[newIdx]
            if (direction < 0 && targetStep === 'type') {
                resetOperationState()
            } else if (direction < 0 && step === 'preflight') {
                setPreflightResults(null)
            }
            setStep(targetStep)
        }
    }

    const [driveBusy, setDriveBusy] = useState(false)

    // Check drive status when entering confirm step
    useEffect(() => {
        if (step === 'confirm') {
            checkDriveStatus()
        }
    }, [step])

    const checkDriveStatus = async () => {
        try {
            const res = await api.getDriveHealth()
            if (res.success && res.data?.drives) {
                const drive0 = res.data.drives.find((d, i) => String(d.id) === '0' || i === 0)
                if (drive0 && (drive0.status === 'busy' || drive0.status === 'reading' || drive0.status === 'writing')) {
                    setDriveBusy(true)
                } else {
                    setDriveBusy(false)
                }
            }
        } catch (e) {
            console.error("Failed to check drive status", e)
        }
    }

    const handleFormatTape = (barcode: string) => {
        if (jobType === 'verify' || jobType === 'restore') return
        setError('')
        setStatusNotice('')
        setFormatConfirmBarcode(barcode)
    }

    const executeFormatTape = async () => {
        if (!formatConfirmBarcode) return
        const barcode = formatConfirmBarcode
        setFormatConfirmBarcode(null)
        setIsLoading(true)
        setError('')
        setStatusNotice('')
        try {
            const res = await api.formatTape(barcode)
            if (res.success) {
                setStatusNotice(`Format started for tape ${barcode}. It will become available once initialization completes.`)
            } else {
                throw new Error(res.error || "Format failed")
            }
        } catch (e: unknown) {
            setError(getErrorMessage(e, "Format failed"))
        } finally {
            setIsLoading(false)
        }
    }

    const handleCreateJob = async () => {
        if (!jobType) return

        setIsLoading(true)
        setError('')

        try {
            if (jobType === 'verify') {
                const tapeErr = validateTapeForOperation(selectedTape, tapes, 'read')
                if (tapeErr) throw new Error(tapeErr)
                const res = await api.post<{ job_id: number }>('/api/verification/start', {
                    tapes: [selectedTape.trim()]
                })
                if (res.success && res.data) {
                    onSuccess?.(res.data.job_id)
                    handleClose()
                } else {
                    throw new Error(res.error || 'Failed to start verification job')
                }
            } else if (jobType === 'restore') {
                const filesRes = await api.getFilesByTape(selectedTape)
                const tapeFiles = (filesRes.success && filesRes.data?.files) ? filesRes.data.files : []
                if (tapeFiles.length === 0) {
                    throw new Error(`No cataloged files found on tape ${selectedTape} to restore`)
                }
                const res = await api.initiateRestore({
                    files: tapeFiles.map((f: CatalogFileRecord) => ({
                        ...(f.id != null ? { id: f.id } : {}),
                        file_path: f.file_path_on_tape || f.file_path || ''
                    })),
                    destination: sourcePath,
                    tape_barcode: selectedTape,
                    restoreType: 'file',
                    confirm: true,
                    overwrite: false
                })
                if (res.success && res.data) {
                    onSuccess?.(res.data.restore_id)
                    handleClose()
                } else {
                    throw new Error(res.error || 'Failed to initiate restore')
                }
            } else {
                const parsedBw = bandwidthLimit.trim() ? Number(bandwidthLimit.trim()) : null
                if (parsedBw !== null && (!Number.isFinite(parsedBw) || (parsedBw !== 0 && (parsedBw < 1 || parsedBw > 10000)))) {
                    throw new Error('Bandwidth limit must be between 1 and 10000 MiB/s (or blank for unlimited)')
                }
                const res = await api.createJob({
                    job_type: jobType,
                    name: `${jobType}_${Date.now()}`,
                    source_id: selectedSourceId ? String(selectedSourceId) : '',
                    source_path: sourcePath || undefined,
                    tapes: [selectedTape],
                    compression: compression ? 'zstd' : 'none',
                    encryption: encryption,
                    encryption_password: encryptionPassword,
                    archival_policy: jobType === 'archive' ? 'delete_source' : 'none',
                    confirm_archive_delete: jobType === 'archive' ? confirmArchive : false,
                    preflight_passed: true,
                    pre_job_hook: preHook,
                    post_job_hook: postHook,
                    bandwidth_limit_mibps: parsedBw || null,
                })

                if (res.success && res.data) {
                    onSuccess?.(res.data.job_id)
                    handleClose()
                } else {
                    throw new Error(res.error || 'Failed to create job')
                }
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Failed to create job')
        } finally {
            setIsLoading(false)
        }
    }

    return (
        <>
        <Modal
            isOpen={isOpen}
            onClose={handleClose}
            ariaLabel="Create New Job"
            className="z-50 p-4"
            panelClassName="w-full max-w-2xl bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden flex flex-col"
        >
                {/* Progress Bar */}
                <div className="h-1 bg-[#27272a]">
                    <div
                        className="h-full bg-primary transition-all duration-300"
                        style={{ width: `${progress}%` }}
                    />
                </div>

                {/* Header */}
                <div className="flex items-center justify-between px-6 py-4 border-b border-[#27272a]">
                    <div className="flex items-center gap-3">
                        <AppIcon name="add_task" className="text-primary text-lg" />
                        <div>
                            <h2 className="text-sm font-bold text-white uppercase tracking-wider">Create New Job</h2>
                            <p className="text-[10px] text-[#a1a1aa] font-mono uppercase">Step {currentStepIndex + 1} of {steps.length}</p>
                        </div>
                    </div>
                    <button
                        type="button"
                        aria-label="Close create job wizard"
                        onClick={handleClose}
                        className="text-[#a1a1aa] hover:text-white transition-colors"
                    >
                        <AppIcon name="close" className="text-lg" />
                    </button>
                </div>

                {/* Content */}
                <div className="p-6 min-h-[320px] overflow-y-auto max-h-[70vh]">
                    {error && (
                        <div role="alert" className="mb-4 p-3 rounded bg-destructive/10 border border-destructive/20 text-destructive text-xs">
                            {error}
                        </div>
                    )}
                    {statusNotice && (
                        <div role="status" className="mb-4 p-3 rounded bg-primary/10 border border-primary/20 text-primary text-xs">
                            {statusNotice}
                        </div>
                    )}

                    {/* Step 1: Job Type */}
                    {step === 'type' && (
                        <div className="space-y-4">
                            <div className="text-center mb-6">
                                <h3 className="text-lg font-semibold text-white">Select Job Type</h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">Choose the type of operation to perform</p>
                            </div>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                                {JOB_TYPES.map((type) => (
                                    <button
                                        key={type.id}
                                        type="button"
                                        onClick={() => handleSelectJobType(type.id)}
                                        className={cn(
                                            "p-4 rounded-lg border text-left transition-all group relative overflow-hidden",
                                            jobType === type.id
                                                ? "bg-primary/10 border-primary/50 ring-1 ring-primary/30"
                                                : "bg-[#09090b] border-[#27272a] hover:border-[#3f3f46]"
                                        )}
                                    >
                                        {/* Risk / Retention Badge */}
                                        {type.risk !== 'neutral' && (
                                            <div className={cn(
                                                "absolute top-2 right-2 px-1.5 py-0.5 rounded text-[7px] font-bold uppercase tracking-widest border",
                                                type.risk === 'retention'
                                                    ? "bg-amber-500/15 border-amber-500/30 text-amber-300"
                                                    : "bg-primary/10 border-primary/20 text-primary"
                                            )}>
                                                {type.risk === 'retention' ? 'Source Retained' : 'Safe'}
                                            </div>
                                        )}

                                        <AppIcon
                                            name={type.icon}
                                            className={cn(
                                                "text-2xl mb-2 block",
                                                jobType === type.id
                                                    ? (type.risk === 'retention' ? 'text-amber-300' : 'text-primary')
                                                    : "text-[#a1a1aa] group-hover:text-white"
                                            )}
                                        />
                                        <div className="text-sm font-bold text-white uppercase tracking-wider">{type.label}</div>
                                        <div className="text-[10px] text-[#a1a1aa] mt-1 mb-2 font-medium">{type.description}</div>

                                        {jobType === type.id && (
                                            <div className={cn(
                                                "text-[10px] leading-relaxed border-t pt-2 animate-in fade-in slide-in-from-top-1 font-medium",
                                                type.risk === 'retention' ? "text-amber-200/90 border-amber-500/20" : "text-primary/90 border-primary/10"
                                            )}>
                                                {type.detail}
                                            </div>
                                        )}
                                    </button>
                                ))}
                            </div>
                        </div>
                    )}

                    {/* Step 2: Source Selection */}
                    {step === 'source' && (
                        <div className="space-y-4">
                            <div className="text-center mb-6">
                                <h3 className="text-lg font-semibold text-white">
                                    {jobType === 'restore' || jobType === 'verify' ? 'Select Source Tape' : 'Select Source'}
                                </h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">
                                    {jobType === 'restore' || jobType === 'verify'
                                        ? 'Choose the tape to read from'
                                        : 'Choose a configured data source or enter a path'
                                    }
                                </p>
                            </div>

                            {jobType === 'restore' || jobType === 'verify' ? (
                                <div className="space-y-2">
                                    <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Source Tape</label>
                                    <TapeSelect
                                        tapes={tapes}
                                        selectedBarcode={selectedTape}
                                        onSelect={(barcode) => { setSelectedTape(barcode); setError(''); }}
                                        filter={(t) => isEligibleDataTape(t, 'read')}
                                        className="h-[320px]"
                                    />
                                    {/* Fallback Input just in case */}
                                    <div className="flex gap-2 mt-2">
                                        <input
                                            type="text"
                                            aria-label="Enter tape barcode manually"
                                            value={selectedTape}
                                            onChange={(e) => { setSelectedTape(e.target.value.toUpperCase()); setError(''); }}
                                            className="flex-1 bg-black/40 border border-[#27272a] rounded px-4 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none transition-all"
                                            placeholder="Or enter barcode manually..."
                                        />
                                    </div>
                                    {manualTapeError && (
                                        <p role="alert" className="text-xs text-red-400 font-medium px-1">
                                            {manualTapeError}
                                        </p>
                                    )}
                                </div>
                            ) : (
                                <div className="space-y-4">
                                    {/* Tabs and Add Source Link */}
                                    <div className="flex items-center justify-between border-b border-[#27272a] mb-4">
                                        <div className="flex">
                                            <button
                                                onClick={() => setSourceTab('managed')}
                                                className={cn(
                                                    "px-4 pb-3 text-[10px] font-bold uppercase tracking-widest border-b-2 transition-colors",
                                                    sourceTab === 'managed' ? "text-primary border-primary" : "text-[#a1a1aa] hover:text-white border-transparent"
                                                )}
                                            >
                                                Managed Sources
                                            </button>
                                            <button
                                                onClick={() => setSourceTab('manual')}
                                                className={cn(
                                                    "px-4 pb-3 text-[10px] font-bold uppercase tracking-widest border-b-2 transition-colors",
                                                    sourceTab === 'manual' ? "text-primary border-primary" : "text-[#a1a1aa] hover:text-white border-transparent"
                                                )}
                                            >
                                                Filesystem / Path
                                            </button>
                                            <button
                                                onClick={() => setSourceTab('upload')}
                                                className={cn(
                                                    "px-4 pb-3 text-[10px] font-bold uppercase tracking-widest border-b-2 transition-colors",
                                                    sourceTab === 'upload' ? "text-primary border-primary" : "text-[#a1a1aa] hover:text-white border-transparent"
                                                )}
                                            >
                                                Browser Upload
                                            </button>
                                        </div>
                                        <Link
                                            to="/settings?tab=Sources"
                                            onClick={onClose}
                                            className="text-[10px] text-primary hover:text-green-300 font-bold uppercase tracking-widest flex items-center gap-1 pb-3 pr-2"
                                        >
                                            <AppIcon name="add" className="text-[14px]" />
                                            Config
                                        </Link>
                                    </div>

                                    {sourceTab === 'managed' ? (
                                        sources.length > 0 ? (
                                            <div className="grid grid-cols-1 gap-2 max-h-[250px] overflow-y-auto custom-scrollbar">
                                                {sources.map(source => (
                                                    <button
                                                        key={source.id}
                                                        onClick={() => {
                                                            setSelectedSourceId(source.id);
                                                            const cfg = source.config || {};
                                                            const resolved =
                                                                cfg.path ||
                                                                (source.type === 's3' && cfg.bucket ? `s3://${cfg.bucket}` : '') ||
                                                                (source.type === 'b2' && cfg.bucket ? `b2://${cfg.bucket}` : '') ||
                                                                (source.type === 'nfs' && cfg.host ? `${cfg.host}:${cfg.export_path || cfg.share || ''}` : '') ||
                                                                ((source.type === 'ssh' || source.type === 'rsync') && cfg.host ? `${cfg.host}:${cfg.remote_path || cfg.path || ''}` : '');
                                                            setSourcePath(resolved);
                                                        }}
                                                        className={cn(
                                                            "flex items-center gap-3 p-3 rounded border text-left transition-all",
                                                            selectedSourceId === source.id
                                                                ? "bg-primary/10 border-primary/50 ring-1 ring-primary/30 shadow-[0_0_15px_rgba(25,230,100,0.1)]"
                                                                : "bg-[#09090b] border-[#27272a] hover:bg-[#18181b] hover:border-[#3f3f46]"
                                                        )}
                                                    >
                                                        <div className={cn(
                                                            "size-8 rounded flex items-center justify-center border",
                                                            source.type === 'smb' ? "bg-blue-500/10 border-blue-500/20 text-blue-400" :
                                                                source.type === 's3' ? "bg-orange-500/10 border-orange-500/20 text-orange-400" :
                                                                    "bg-[#27272a] border-[#3f3f46] text-[#a1a1aa]"
                                                        )}>
                                                            <AppIcon
                                                                name={source.type === 'smb' ? 'folder_shared' : source.type === 's3' ? 'cloud' : 'storage'}
                                                                className="text-lg"
                                                            />
                                                        </div>
                                                        <div>
                                                            <div className="text-xs font-bold text-white mb-0.5">{source.name}</div>
                                                            <div className="text-[10px] text-[#a1a1aa] font-mono truncate max-w-[200px] flex items-center gap-1">
                                                                {source.config?.path || source.config?.bucket || source.config?.host || 'No path configured'}
                                                            </div>
                                                        </div>
                                                        {selectedSourceId === source.id && (
                                                            <AppIcon name="check_circle" className="text-primary text-xl ml-auto animate-in zoom-in spin-in-180 duration-300" />
                                                        )}
                                                    </button>
                                                ))}
                                            </div>
                                        ) : (
                                            <div className="text-center py-10 border border-dashed border-[#27272a] rounded bg-[#09090b]">
                                                <AppIcon name="cloud_off" className="text-4xl text-[#a1a1aa] mb-2 mx-auto block" />
                                                <p className="text-xs text-[#a1a1aa] mb-4">No managed sources configured</p>
                                                <button onClick={() => setSourceTab('manual')} className="text-[10px] text-primary hover:underline uppercase font-bold tracking-widest">
                                                    Enter path manually
                                                </button>
                                            </div>
                                        )
                                    ) : sourceTab === 'manual' ? (
                                        <div className="space-y-4">
                                            <div className="bg-[#09090b] border border-[#27272a] rounded p-4">
                                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest block mb-2">Local or Network Path</label>
                                                <div className="flex gap-2">
                                                    <span className="flex items-center justify-center size-10 rounded bg-[#27272a] text-[#a1a1aa] border border-[#3f3f46]">
                                                        <AppIcon name="folder_open" className="text-lg" />
                                                    </span>
                                                    <input
                                                        type="text"
                                                        value={sourcePath}
                                                        onChange={(e) => {
                                                            setSourcePath(e.target.value);
                                                            setSelectedSourceId(null);
                                                        }}
                                                        className="flex-1 bg-black/40 border border-[#27272a] rounded px-4 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all placeholder:text-[#3f3f46]"
                                                        placeholder="//server/share or /local/path"
                                                    />
                                                </div>
                                                <p className="text-[10px] text-[#a1a1aa] mt-2 pl-1">
                                                    Enter the full path to the directory you want to back up.
                                                    <br />For network shares, ensure the path is mounted or accessible.
                                                </p>
                                            </div>
                                        </div>
                                    ) : (
                                        <div className="space-y-4">
                                            <BrowserUploadStep
                                                groupId={uploadGroupId}
                                                onUploadComplete={(paths) => {
                                                    // Set sourcePath to the directory containing uploads
                                                    if (paths.length > 0) {
                                                        // paths[0] is like .../ready/<groupId>/filename
                                                        // We want .../ready/<groupId>
                                                        // Simple split/join safely
                                                        const p = paths[0];
                                                        const idx = p.lastIndexOf('/');
                                                        const dir = idx > 0 ? p.substring(0, idx) : p;
                                                        setSourcePath(dir);
                                                    }
                                                }}
                                            />
                                            {sourcePath && (
                                                <div className="flex items-center gap-2 p-3 bg-green-500/10 border border-green-500/20 rounded-md">
                                                    <AppIcon name="check_circle" className="text-green-500 text-lg" />
                                                    <div>
                                                        <p className="text-xs font-bold text-green-500">Uploads Staged Successfully</p>
                                                        <p className="text-[10px] text-green-400/80 font-mono break-all">{sourcePath}</p>
                                                    </div>
                                                </div>
                                            )}
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step 3: Destination Selection */}
                    {step === 'destination' && (
                        <div className="space-y-4">
                            <div className="text-center mb-6">
                                <h3 className="text-lg font-semibold text-white">
                                    {jobType === 'restore' ? 'Select Destination Folder' : 'Select Destination Tape'}
                                </h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">
                                    {jobType === 'restore'
                                        ? 'Choose where to restore the files'
                                        : 'Choose the target tape for this operation'}
                                </p>
                            </div>

                            {jobType === 'restore' ? (
                                <div className="space-y-4">
                                    <div className="bg-[#09090b] border border-[#27272a] rounded p-4 space-y-4">
                                        <div className="space-y-2">
                                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest block px-1">Internal Restore Folder (Recommended)</label>
                                            <button
                                                onClick={() => setSourcePath('/var/lib/fossilsafe/restore')}
                                                className={cn(
                                                    "w-full flex items-center gap-3 p-3 rounded border text-left transition-all",
                                                    sourcePath === '/var/lib/fossilsafe/restore'
                                                        ? "bg-primary/10 border-primary/50 text-white"
                                                        : "bg-black/40 border-[#27272a] text-[#a1a1aa] hover:bg-[#18181b]"
                                                )}
                                            >
                                                <AppIcon name="folder_special" className="text-primary text-lg" />
                                                <div className="flex-1">
                                                    <div className="text-xs font-bold uppercase tracking-wider">Fast Internal Storage</div>
                                                    <div className="text-[10px] font-mono opacity-60">/var/lib/fossilsafe/restore</div>
                                                </div>
                                                {sourcePath === '/var/lib/fossilsafe/restore' && (
                                                    <AppIcon name="check_circle" className="text-primary text-lg" />
                                                )}
                                            </button>
                                        </div>

                                        <div className="space-y-2 pt-2 border-t border-[#27272a]">
                                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest block px-1">Custom Absolute Path</label>
                                            <div className="flex gap-2">
                                                <input
                                                    type="text"
                                                    value={sourcePath === '/var/lib/fossilsafe/restore' ? '' : sourcePath}
                                                    onChange={(e) => {
                                                        setSourcePath(e.target.value);
                                                        setSelectedSourceId(null);
                                                    }}
                                                    className="flex-1 bg-black/40 border border-[#27272a] rounded px-4 py-2.5 text-sm font-mono text-white focus:border-primary/50 outline-none transition-all placeholder:text-[#3f3f46]"
                                                    placeholder="/mnt/restores/my_data"
                                                />
                                            </div>
                                            <p className="text-[10px] text-[#a1a1aa] mt-1 pr-1 italic">
                                                Ensure the appliance has write permissions to this directory.
                                            </p>
                                        </div>
                                    </div>
                                </div>
                            ) : (
                                <div className="space-y-2">
                                    <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Target Tape</label>
                                    <TapeSelect
                                        tapes={tapes}
                                        selectedBarcode={selectedTape}
                                        onSelect={(barcode) => setSelectedTape(barcode)}
                                        filter={(t) => isEligibleDataTape(t, 'write')}
                                        className="h-[320px]"
                                    />

                                    {/* Real-time Capacity Feedback */}
                                    {(estimatedSize !== null && selectedTape) && (
                                        <div className={cn(
                                            "mt-4 p-3 rounded-md border flex items-start gap-3 animate-in fade-in slide-in-from-top-2 duration-300",
                                            capacityResult?.sufficient
                                                ? "bg-primary/10 border-primary/20"
                                                : "bg-destructive/10 border-destructive/20"
                                        )}>
                                            <AppIcon
                                                name={isValidatingCapacity ? 'sync' : (capacityResult?.sufficient ? 'check_circle' : 'warning')}
                                                className={cn(
                                                    "mt-0.5 text-lg",
                                                    isValidatingCapacity && "animate-spin",
                                                    capacityResult?.sufficient ? "text-primary" : "text-destructive-text"
                                                )}
                                            />
                                            <div className="flex-1">
                                                <div className="flex items-center justify-between">
                                                    <span className="text-[10px] font-bold uppercase tracking-wider text-white">Capacity Validation</span>
                                                    {isValidatingCapacity && <span className="text-[8px] animate-pulse text-primary font-mono">CALCULATING...</span>}
                                                </div>
                                                <div className="text-[10px] text-[#a1a1aa] mt-1">
                                                    Source: <span className="font-mono text-[#a1a1aa]">{format_bytes(estimatedSize || 0)}</span>
                                                    <span className="mx-2 opacity-30">|</span>
                                                    Selectable: <span className="font-mono text-[#a1a1aa]">{format_bytes(capacityResult?.total_available || 0)}</span>
                                                </div>
                                                {!isValidatingCapacity && capacityResult && !capacityResult.sufficient && (
                                                    <div className="text-[10px] text-destructive-text font-bold mt-1.5 flex items-center gap-1">
                                                        <AppIcon name="error" className="text-[12px]" />
                                                        INSUFFICIENT SPACE: Need {format_bytes(capacityResult.shortage || 0)} more.
                                                    </div>
                                                )}
                                                {!isValidatingCapacity && capacityResult?.sufficient && (
                                                    <div className="text-[10px] text-primary font-bold mt-1.5 flex items-center gap-1">
                                                        <AppIcon name="verified" className="text-[12px]" />
                                                        READY: Sufficient capacity on selected media.
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step: Consistency & Hooks */}
                    {step === 'hooks' && (
                        <div className="space-y-6 animate-in fade-in slide-in-from-right-4 duration-300">
                                <div className="text-center mb-6">
                                    <h3 className="text-lg font-semibold text-white">Consistency Hooks</h3>
                                    <p className="text-xs text-[#a1a1aa] mt-1">Configure pre- and post-execution scripts for data consistency</p>
                                </div>

                                <div className="p-4 bg-primary/5 border border-primary/20 rounded-lg flex gap-4 items-start">
                                    <AppIcon name="security" className="text-primary text-xl" />
                                    <div className="space-y-1">
                                        <div className="text-[10px] font-bold text-primary uppercase tracking-widest">Consistency Warning</div>
                                        <p className="text-[10px] text-primary/70 leading-relaxed font-medium">
                                            Hooks run with appliance privileges. Ensure scripts in <code className="bg-primary/10 px-1 rounded">/etc/fossilsafe/hooks.d/</code> are secure and tested.
                                            Pre-hooks can abort the job if they exit with a non-zero code.
                                        </p>
                                    </div>
                                </div>

                                <div className="grid grid-cols-1 gap-6">
                                    <div className="space-y-3">
                                        <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Pre-Execution Hook (Consistency Check/Quiesce)</label>
                                        <select
                                            value={preHook}
                                            onChange={(e) => setPreHook(e.target.value)}
                                            className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-2.5 text-sm text-white focus:border-primary/50 outline-none transition-all appearance-none cursor-pointer"
                                        >
                                            <option value="">None (Standard Backup)</option>
                                            {availableHooks.pre.map(hook => (
                                                <option key={hook.id} value={hook.id}>{hook.name} ({hook.id})</option>
                                            ))}
                                        </select>
                                        <p className="text-[9px] text-[#a1a1aa] px-1 italic">Runs before backup starts. Use for database dumping or FS snapshots.</p>
                                    </div>

                                    <div className="space-y-3">
                                        <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Post-Execution Hook (Cleanup/Restart)</label>
                                        <select
                                            value={postHook}
                                            onChange={(e) => setPostHook(e.target.value)}
                                            className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-2.5 text-sm text-white focus:border-primary/50 outline-none transition-all appearance-none cursor-pointer"
                                        >
                                            <option value="">None (Standard Cleanup)</option>
                                            {availableHooks.post.map(hook => (
                                                <option key={hook.id} value={hook.id}>{hook.name} ({hook.id})</option>
                                            ))}
                                        </select>
                                        <p className="text-[9px] text-[#a1a1aa] px-1 italic">Runs after backup completes. Use for restarting services or cleanup.</p>
                                    </div>
                                </div>
                        </div>
                    )}

                    {/* Step: Preflight & Spanning Preview */}
                    {step === 'preflight' && (
                        <div className="space-y-6 animate-in fade-in slide-in-from-right-4 duration-300">
                            <div className="text-center mb-6">
                                <h3 className="text-lg font-semibold text-white">Preflight Inspection</h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">Verification of hardware readiness and data distribution</p>
                            </div>

                            {isPreflighting ? (
                                <div className="py-20 flex flex-col items-center justify-center space-y-4">
                                    <div className="size-12 rounded-full border-2 border-primary/20 border-t-primary animate-spin" />
                                    <p className="text-xs font-mono text-primary animate-pulse">ALGORITHMIC SCAN IN PROGRESS...</p>
                                </div>
                            ) : preflightResults && (
                                <div className="space-y-6">
                                    {/* Tape Readiness */}
                                    <div className="space-y-3">
                                        <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Hardware Readiness</label>
                                        <div className="grid grid-cols-1 gap-2">
                                            <div className="flex items-center gap-3 p-3 bg-black/40 border border-[#27272a] rounded">
                                                <AppIcon
                                                    name={preflightResults.result?.estimates?.sufficient_tapes ? 'check_circle' : 'warning'}
                                                    className={cn(
                                                        "text-lg",
                                                        preflightResults.result?.estimates?.sufficient_tapes ? "text-primary" : "text-destructive-text"
                                                    )}
                                                />
                                                <div className="flex-1">
                                                    <div className="text-xs font-bold text-white uppercase tracking-wider">Tape Media</div>
                                                    <div className="text-[10px] text-[#a1a1aa] font-medium">
                                                        {preflightResults.result?.estimates?.sufficient_tapes
                                                            ? `Sufficient media available (${preflightResults.result?.estimates?.available_tapes} tapes)`
                                                            : `Insufficient media: Need ${preflightResults.result?.estimates?.tapes_needed_compressed}, have ${preflightResults.result?.estimates?.available_tapes}`
                                                        }
                                                    </div>
                                                </div>
                                            </div>
                                        </div>
                                    </div>

                                    {/* Spanning Forecast */}
                                    <div className="space-y-3">
                                        <div className="flex items-center justify-between px-1">
                                            <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest">Spanning Forecast</label>
                                            <span className="text-[9px] font-mono text-primary uppercase">Estimated Layout</span>
                                        </div>
                                        <div className="bg-[#09090b] border border-[#27272a] rounded-lg p-4 space-y-4">
                                                <div className="flex items-center gap-6">
                                                    <div className="flex flex-col">
                                                        <span className="text-[8px] font-bold text-[#a1a1aa] uppercase tracking-tight">Total Est. Size</span>
                                                        <span className="text-sm font-mono text-white font-bold">{format_bytes(preflightResults.result?.estimates?.total_size ?? preflightResults.result?.estimates?.total_bytes ?? 0)}</span>
                                                    </div>
                                                    <div className="h-8 w-px bg-[#27272a]"></div>
                                                    <div className="flex flex-col">
                                                        <span className="text-sm font-mono text-white font-bold">{preflightResults.result?.estimates?.tapes_needed_compressed} {preflightResults.result?.estimates?.detected_generation || 'LTO'} Tapes</span>
                                                    </div>
                                                </div>

                                                {/* Visual Tape Spanning Bar */}
                                                <div className="space-y-2">
                                                    <div className="flex justify-between text-[8px] font-mono text-[#a1a1aa]">
                                                        <span>MEDIA_SPANNING_FORECAST</span>
                                                        <span>{preflightResults.result?.estimates?.tapes_needed_compressed} SEGMENTS</span>
                                                    </div>
                                                    <div className="flex gap-1 h-2">
                                                        {Array.from({ length: preflightResults.result?.estimates?.tapes_needed_compressed || 1 }).map((_, i) => (
                                                            <div
                                                                key={i}
                                                                className="flex-1 bg-primary/40 rounded-sm border border-primary/20 shadow-[0_0_5px_rgba(25,230,100,0.2)] animate-pulse"
                                                                style={{ animationDelay: `${i * 150}ms` }}
                                                            />
                                                        ))}
                                                    </div>
                                                </div>
                                            </div>
                                        <p className="text-[9px] text-[#a1a1aa] italic mt-2 border-t border-[#27272a] pt-2">
                                            * Estimates based on 2.5:1 hardware-assisted compression. Actual utilization depends on data entropy.
                                        </p>
                                    </div>

                                    {/* Resolve Tape Initialization */}
                                    {tapes.find(t => t.barcode === selectedTape && !t.ltfs_formatted) && (
                                        <div className="p-3 bg-orange-500/10 border border-orange-500/20 rounded-md flex items-center justify-between">
                                            <div className="flex items-center gap-2">
                                                <AppIcon name="info" className="text-orange-400 text-lg" />
                                                <p className="text-[10px] font-bold text-orange-400 uppercase tracking-widest">Selected tape requires initialization</p>
                                            </div>
                                            <button
                                                onClick={() => handleFormatTape(selectedTape)}
                                                className="px-3 py-1 bg-orange-500/20 hover:bg-orange-500/30 text-orange-400 text-[10px] font-bold uppercase rounded border border-orange-500/30"
                                            >
                                                Initialize Now
                                            </button>
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    )}

                    {/* Step 4: Confirmation */}
                    {step === 'confirm' && (
                        <div className="space-y-6">
                            <div className="text-center mb-4">
                                <h3 className="text-lg font-semibold text-white">Review & Confirm</h3>
                                <p className="text-xs text-[#a1a1aa] mt-1">Verify the job details before creating</p>
                            </div>

                            <div className="bg-[#09090b] border border-[#27272a] rounded-lg p-4 space-y-3">
                                <div className="flex justify-between items-center py-2 border-b border-[#27272a]">
                                    <span className="text-[10px] text-[#a1a1aa] uppercase tracking-wider">Job Type</span>
                                    <span className="text-sm font-mono text-primary uppercase font-bold">
                                        {jobType === 'verify' ? 'Verify (Read-Only)' : jobType}
                                    </span>
                                </div>
                                {jobType !== 'verify' && (
                                    <div className="flex justify-between items-center py-2 border-b border-[#27272a]">
                                        <span className="text-[10px] text-[#a1a1aa] uppercase tracking-wider">
                                            {jobType === 'restore' ? 'Destination Path' : 'Source'}
                                        </span>
                                        <span className="text-xs font-mono text-white truncate max-w-[300px]">{sourcePath}</span>
                                    </div>
                                )}
                                <div className="flex justify-between items-center py-2">
                                    <span className="text-[10px] text-[#a1a1aa] uppercase tracking-wider">
                                        {jobType === 'verify' || jobType === 'restore' ? 'Source Tape' : 'Target Tape'}
                                    </span>
                                    <span className="text-sm font-mono text-white">{selectedTape}</span>
                                </div>
                            </div>

                            {jobType === 'verify' && (
                                <div className="p-3 bg-primary/5 border border-primary/20 rounded-lg text-xs text-primary/90">
                                    Read-only integrity check: reads cataloged files and verifies checksums without modifying or initializing tape media.
                                </div>
                            )}

                            {/* Advanced Options (Backup/Archive only) */}
                            {(jobType === 'backup' || jobType === 'archive') && (
                            <>
                            <div className="grid grid-cols-2 gap-4">
                                <div className={cn(
                                    "flex items-center justify-between p-3 rounded border transition-all",
                                    compression ? "bg-primary/5 border-primary/30" : "bg-black/40 border-[#27272a]"
                                )}>
                                    <div className="flex items-center gap-2">
                                        <AppIcon name="compress" className="text-[16px] text-[#a1a1aa]" />
                                        <span className="text-[10px] font-bold text-white uppercase tracking-wider">Compression</span>
                                    </div>
                                    <input type="checkbox" checked={compression} onChange={e => setCompression(e.target.checked)} className="accent-primary" />
                                </div>
                                <div className="space-y-2">
                                    <div className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-wider px-1">Encryption Mode</div>
                                    <div className="grid grid-cols-3 gap-2">
                                        {([
                                            { id: 'none', label: 'None', icon: 'lock_open' },
                                            { id: 'software', label: 'Software', icon: 'enhanced_encryption' },
                                            { id: 'hardware', label: 'Hardware', icon: 'key' }
                                        ] as const).map((type) => (
                                            <button
                                                key={type.id}
                                                type="button"
                                                onClick={() => setEncryption(type.id)}
                                                className={cn(
                                                    "flex flex-col items-center justify-center p-2 rounded border transition-all gap-1",
                                                    encryption === type.id
                                                        ? "bg-primary/10 border-primary/40 text-primary"
                                                        : "bg-black/40 border-[#27272a] text-[#a1a1aa] hover:border-[#3f3f46]"
                                                )}
                                            >
                                                <AppIcon name={type.icon} className="text-lg" />
                                                <span className="text-[9px] font-bold uppercase tracking-tighter">{type.label}</span>
                                            </button>
                                        ))}
                                    </div>
                                    </div>
                            </div>

                            <div className="space-y-1.5">
                                <label htmlFor="wizard-bandwidth-limit" className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-wider px-1">
                                    Bandwidth Limit (MiB/s, blank = unlimited)
                                </label>
                                <input
                                    id="wizard-bandwidth-limit"
                                    type="number"
                                    min={1}
                                    max={10000}
                                    step="any"
                                    value={bandwidthLimit}
                                    onChange={(e) => setBandwidthLimit(e.target.value)}
                                    placeholder="Unlimited"
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none"
                                />
                            </div>

                            {/* Zero-Knowledge Passphrase Input */}
                            {encryption === 'software' && (
                                <div className="space-y-3 p-4 bg-orange-500/5 border border-orange-500/20 rounded-lg animate-in fade-in slide-in-from-top-2">
                                    <div className="flex items-center gap-2">
                                        <AppIcon name="enhanced_encryption" className="text-orange-400 text-sm" />
                                        <label className="text-[10px] font-bold text-orange-400 uppercase tracking-widest">Zero-Knowledge Passphrase</label>
                                    </div>
                                    <input
                                        type="password"
                                        value={encryptionPassword}
                                        onChange={(e) => setEncryptionPassword(e.target.value)}
                                        placeholder="Enter strong encryption passphrase..."
                                        className="w-full bg-black/40 border border-[#27272a] rounded px-4 py-2.5 text-xs font-mono text-white focus:border-orange-500/50 outline-none transition-all"
                                    />
                                    <div className="p-2.5 bg-destructive/10 border border-destructive/20 rounded flex gap-2">
                                        <AppIcon name="warning" className="text-destructive-text text-sm" />
                                        <p className="text-[9px] text-destructive/80 font-bold leading-normal uppercase">
                                            CRITICAL: FossilSafe does NOT store this passphrase. If lost, data recovery is impossible.
                                        </p>
                                    </div>
                                </div>
                            )}

                            {/* Encryption Information Info */}
                            {encryption !== 'none' && encryption !== 'software' && (
                                <div className="p-3 bg-blue-500/10 border border-blue-500/20 rounded-lg flex gap-3">
                                    <AppIcon name="memory" className="text-blue-400 text-lg" />
                                    <div>
                                        <div className="text-[10px] font-bold text-blue-400 uppercase tracking-widest mb-1">
                                            Hardware Encryption (LTO native)
                                        </div>
                                        <p className="text-[10px] text-blue-400/80 leading-relaxed font-medium">
                                            Enables native LTO drive encryption. Keys are sent securely to the drive hardware.
                                        </p>
                                    </div>
                                </div>
                            )}

                            {/* Drive Busy Warning */}
                            {driveBusy && (
                                <div className="p-3 bg-yellow-500/10 border border-yellow-500/20 rounded-lg flex gap-3 animate-in fade-in slide-in-from-bottom-2">
                                    <AppIcon name="schedule" className="text-yellow-500 text-lg" />
                                    <div>
                                        <div className="text-[10px] font-bold text-yellow-500 uppercase tracking-widest mb-1">Queue Warning</div>
                                        <p className="text-[10px] text-yellow-500/80 leading-relaxed font-medium">
                                            The tape drive is currently busy. This job will be queued and start automatically when the drive becomes available.
                                        </p>
                                    </div>
                                </div>
                            )}

                            {/* Archive Warning */}
                            {jobType === 'archive' && (
                                <div className="p-4 bg-amber-500/10 border border-amber-500/30 rounded-lg">
                                    <label className="flex items-start gap-4 cursor-pointer">
                                        <input
                                            type="checkbox"
                                            checked={confirmArchive}
                                            onChange={(e) => setConfirmArchive(e.target.checked)}
                                            className="mt-1 accent-primary"
                                        />
                                        <div>
                                            <div className="text-[10px] font-bold text-amber-300 uppercase tracking-widest mb-1">Archive Policy Confirmation</div>
                                            <p className="text-[10px] text-amber-200/90 leading-relaxed font-medium">
                                                I authorize the Archive policy and acknowledge that automatic source deletion is currently disabled for safety (to prevent deleting files modified or replaced during backup). Unlike a Move workflow, verified source files remain on disk with audit retention warnings until manually cleaned up.
                                            </p>
                                        </div>
                                    </label>
                                </div>
                            )}
                            </>
                            )}
                        </div>
                    )}
                </div>

                {/* Footer */}
                <div className="flex items-center justify-between px-6 py-4 border-t border-[#27272a] bg-[#09090b]">
                    <div className="flex items-center gap-2">
                        <button type="button" onClick={handleClose} className="px-4 py-2 text-[#a1a1aa] hover:text-white text-xs font-bold uppercase tracking-wider">
                            Cancel
                        </button>
                        {(jobType === 'backup' || jobType === 'archive') && step === 'destination' && selectedTape && (
                            tapes.find(t => t.barcode === selectedTape && !t.ltfs_formatted) && (
                                <button
                                    type="button"
                                    onClick={() => handleFormatTape(selectedTape)}
                                    className="text-[10px] text-orange-400 hover:text-orange-300 font-bold uppercase tracking-widest flex items-center gap-1"
                                >
                                    <AppIcon name="format_shapes" className="text-sm" />
                                    Initialize Tape
                                </button>
                            )
                        )}
                    </div>
                    <div className="flex gap-2">
                        {currentStepIndex > 0 && (
                            <button type="button" onClick={() => handleChangeStep(-1)} className="px-4 py-2 bg-[#27272a] hover:bg-[#3f3f46] text-white text-xs font-bold uppercase rounded">
                                Back
                            </button>
                        )}
                        <button
                            type="button"
                            onClick={step === 'confirm' ? handleCreateJob : handleNextStep}
                            disabled={!canProceed() || isLoading || isPreflighting}
                            className={cn(
                                "px-6 py-2 bg-primary hover:bg-green-400 text-black text-xs font-bold uppercase rounded shadow-glow transition-all",
                                (!canProceed() || isLoading || isPreflighting) && "opacity-50 cursor-not-allowed"
                            )}
                        >
                            {step === 'confirm'
                                ? (isLoading ? 'Starting...' : jobType === 'verify' ? 'Run Verification' : jobType === 'restore' ? 'Start Restore' : 'Create Job')
                                : (isPreflighting ? 'Preflighting...' : 'Next')}
                        </button>
                    </div>
                </div>
        </Modal>
        <ConfirmationModal
            isOpen={Boolean(formatConfirmBarcode)}
            onClose={() => setFormatConfirmBarcode(null)}
            onConfirm={executeFormatTape}
            title="Initialize LTFS Tape"
            message={`Are you sure you want to format tape ${formatConfirmBarcode || ''}? This will erase all existing data on the cartridge.`}
            confirmText="Format Tape"
            variant="danger"
        />
        </>
    )
}
