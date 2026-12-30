import React, { useState, useEffect, useCallback, useRef } from "react"
import { cn } from "@/lib/utils"
import {
    api,
    LogEntryRecord,
    LogStatsRecord,
    MaintenanceWindow,
    ReclaimCandidate,
    Tape,
} from "@/lib/api"
import { getErrorMessage } from "@/lib/errors"
import { formatLocalTimestamp, formatStorageBytes } from "@/lib/format"
import { isEligibleDataTape } from "@/lib/media"
import { useAuth } from "@/contexts/authStore"
import { useToast } from "@/contexts/toastStore"
import { AppIcon } from "@/components/ui/AppIcon"
import { Loader2 } from "lucide-react"
import { OpenConfirmFn } from "./types"

interface MaintenanceTabProps {
    isDemoMode: boolean
    openConfirm: OpenConfirmFn
    onOpenExportModal: (tapes: Tape[]) => void
}

const WEEK_DAYS = [
    { id: 0, label: 'Mon' },
    { id: 1, label: 'Tue' },
    { id: 2, label: 'Wed' },
    { id: 3, label: 'Thu' },
    { id: 4, label: 'Fri' },
    { id: 5, label: 'Sat' },
    { id: 6, label: 'Sun' },
]

export default function MaintenanceTab({ isDemoMode, openConfirm, onOpenExportModal }: MaintenanceTabProps) {
    const { user } = useAuth()
    const { showToast } = useToast()
    const isAdmin = user?.role === 'admin'
    const canModifyWindows = user?.role === 'admin' || user?.role === 'operator'

    const [tapes, setTapes] = useState<Tape[]>([])
    const [syncLoading, setSyncLoading] = useState(false)

    // KMS & Streaming State
    const [kmsConfig, setKmsConfig] = useState<{
        type: 'local' | 'vault'
        vault_addr: string
        mount_path: string
        vault_token: string
        vault_token_configured: boolean
    }>({ type: 'local', vault_addr: '', mount_path: 'secret', vault_token: '', vault_token_configured: false })
    const [kmsStatus, setKmsStatus] = useState<{ type?: string; available?: boolean; error?: string } | null>(null)
    const [kmsLoading, setKmsLoading] = useState(false)

    const [streamingConfig, setStreamingConfig] = useState<{
        enabled: boolean
        max_queue_size_gb: number
        max_queue_files: number
        producer_threads: number
    }>({ enabled: false, max_queue_size_gb: 10, max_queue_files: 1000, producer_threads: 2 })
    const [streamingLoading, setStreamingLoading] = useState(false)

    // Mail Slot State
    const [mailSlotConfig, setMailSlotConfig] = useState<{
        enabled: boolean
        auto_detect: boolean
        manual_index?: number
    }>({ enabled: true, auto_detect: true })
    const [mailSlotLoading, setMailSlotLoading] = useState(false)
    const [mailSlotHardware, setMailSlotHardware] = useState<{ enabled: boolean; count: number } | null>(null)

    // Logs State & Viewer
    const [logRetentionSelection, setLogRetentionSelection] = useState<string>('')
    const [logEntries, setLogEntries] = useState<LogEntryRecord[]>([])
    const [logStats, setLogStats] = useState<LogStatsRecord | null>(null)
    const [logsLoading, setLogsLoading] = useState(false)
    const [logsError, setLogsError] = useState<string | null>(null)
    const [logLevel, setLogLevel] = useState<string>('all')
    const [logCategory, setLogCategory] = useState<string>('')
    const [logPage, setLogPage] = useState(0)
    const logPageSize = 20

    // Maintenance Windows State
    const [windows, setWindows] = useState<MaintenanceWindow[]>([])
    const [windowsLoading, setWindowsLoading] = useState(false)
    const [windowName, setWindowName] = useState('')
    const [windowStart, setWindowStart] = useState('02:00')
    const [windowEnd, setWindowEnd] = useState('05:00')
    const [windowRecurring, setWindowRecurring] = useState(true)
    const [windowDays, setWindowDays] = useState<number[]>([0, 2, 4])
    const [addingWindow, setAddingWindow] = useState(false)

    // Config Export/Import State (Admin)
    const [exportingConfig, setExportingConfig] = useState(false)
    const [importingConfig, setImportingConfig] = useState(false)
    const [configFeedback, setConfigFeedback] = useState<{ type: 'success' | 'error'; message: string } | null>(null)
    const configInputRef = useRef<HTMLInputElement | null>(null)

    // Tape Reclamation State (Admin)
    const [reclaimThreshold, setReclaimThreshold] = useState(50)
    const [reclaimCandidates, setReclaimCandidates] = useState<ReclaimCandidate[]>([])
    const [reclaimLoading, setReclaimLoading] = useState(false)
    const [reclaimError, setReclaimError] = useState<string | null>(null)
    const [selectedReclaimSources, setSelectedReclaimSources] = useState<string[]>([])
    const [reclaimDestBarcode, setReclaimDestBarcode] = useState('')
    const [startingReclaim, setStartingReclaim] = useState(false)

    const fetchTapes = useCallback(async () => {
        if (isDemoMode) {
            setTapes([
                { barcode: 'A00124L8', status: 'available', location_type: 'slot', capacity_bytes: 12000000000000, used_bytes: 3000000000000 },
                { barcode: 'A00125L8', status: 'available', location_type: 'slot', capacity_bytes: 12000000000000, used_bytes: 500000000000 },
            ])
            return
        }
        try {
            const res = await api.getTapes()
            if (res.success && res.data) {
                setTapes(res.data.tapes || [])
            }
        } catch {
            // Ignore in partial test mocks
        }
    }, [isDemoMode])

    const fetchMailSlotConfig = useCallback(async () => {
        if (isDemoMode) return
        setMailSlotLoading(true)
        try {
            const res = await api.getMailSlotConfig()
            if (res.success && res.data) {
                setMailSlotConfig(res.data)
            }
        } catch (e) {
            console.error(e)
        } finally {
            setMailSlotLoading(false)
        }
    }, [isDemoMode])

    const fetchKMSConfig = useCallback(async () => {
        if (isDemoMode) {
            setKmsConfig({ type: 'local', vault_addr: '', mount_path: 'secret', vault_token: '', vault_token_configured: false })
            setKmsStatus({ type: 'LocalKeyProvider', available: true })
            return
        }
        try {
            const [cfgRes, statusRes] = await Promise.all([
                api.getKMSConfig(),
                api.getKMSStatus().catch(() => null),
            ])
            if (cfgRes.success && cfgRes.data) {
                setKmsConfig({ ...cfgRes.data, vault_token: '' })
            }
            if (statusRes?.success && statusRes.data) {
                setKmsStatus(statusRes.data)
            } else {
                setKmsStatus(null)
            }
        } catch (e) {
            console.error(e)
        }
    }, [isDemoMode])

    const fetchStreamingConfig = useCallback(async () => {
        if (isDemoMode) {
            setStreamingConfig({ enabled: false, max_queue_size_gb: 10, max_queue_files: 1000, producer_threads: 2 })
            return
        }
        try {
            const res = await api.getStreamingConfig()
            if (res.success && res.data) {
                setStreamingConfig(res.data)
            }
        } catch (e) {
            console.error(e)
        }
    }, [isDemoMode])

    const fetchMaintenanceWindows = useCallback(async () => {
        if (isDemoMode) {
            setWindows([
                { id: 1, name: 'Overnight Maintenance', start_time: '02:00', end_time: '04:00', recurring: true, days: [0, 3] },
            ])
            return
        }
        if (typeof api.getMaintenanceWindows !== 'function') return
        setWindowsLoading(true)
        try {
            const res = await api.getMaintenanceWindows()
            if (res.success && res.data) {
                setWindows(res.data.windows || [])
            }
        } catch {
            // Optional endpoint in minimal mocks
        } finally {
            setWindowsLoading(false)
        }
    }, [isDemoMode])

    const fetchLogs = useCallback(async () => {
        if (isDemoMode) {
            setLogEntries([
                { id: 1, timestamp: new Date().toISOString(), level: 'info', category: 'system', message: 'Demo appliance ready' },
                { id: 2, timestamp: new Date().toISOString(), level: 'warning', category: 'tape', message: 'Simulated cleaning reminder' },
            ])
            setLogStats({ total_in_memory: 2, by_level: { info: 1, warning: 1 } })
            return
        }
        if (typeof api.getLogs !== 'function') return
        setLogsLoading(true)
        setLogsError(null)
        try {
            const [logsRes, statsRes] = await Promise.all([
                api.getLogs({
                    level: logLevel,
                    category: logCategory.trim() || undefined,
                    limit: logPageSize,
                    offset: logPage * logPageSize,
                }),
                typeof api.getLogStats === 'function' ? api.getLogStats().catch(() => null) : Promise.resolve(null),
            ])
            if (logsRes?.success && logsRes.data) {
                setLogEntries(logsRes.data.logs || [])
            } else if (logsRes && !logsRes.success && logsRes.error) {
                setLogsError(logsRes.error)
            }
            if (statsRes?.success && statsRes.data) {
                setLogStats(statsRes.data)
            }
        } catch (err) {
            setLogsError(err instanceof Error ? err.message : 'Failed to fetch logs')
        } finally {
            setLogsLoading(false)
        }
    }, [isDemoMode, logLevel, logCategory, logPage])

    useEffect(() => {
        void fetchTapes()
        void fetchKMSConfig()
        void fetchStreamingConfig()
        void fetchMailSlotConfig()
        void fetchMaintenanceWindows()
        if (!isDemoMode && typeof api.getSystemStats === 'function') {
            api.getSystemStats().then((res) => {
                if (res?.success && res.data) {
                    setMailSlotHardware({
                        enabled: Boolean(res.data.mailslot_enabled),
                        count: Number(res.data.mailslot_count ?? 0),
                    })
                }
            }).catch(() => {})
        }
    }, [isDemoMode, fetchTapes, fetchKMSConfig, fetchStreamingConfig, fetchMailSlotConfig, fetchMaintenanceWindows])

    useEffect(() => {
        void fetchLogs()
    }, [fetchLogs])

    const handleUpdateMailSlotConfig = async (updates: Partial<{ enabled: boolean; auto_detect: boolean; manual_index?: number }>) => {
        const newConfig = { ...mailSlotConfig, ...updates }
        setMailSlotConfig(newConfig)
        try {
            const res = await api.updateMailSlotConfig(updates)
            if (!res.success) {
                showToast('Failed to update mail slot config: ' + (res.error || 'Unknown error'), 'error')
                void fetchMailSlotConfig()
            } else {
                showToast('Mail slot preference updated', 'success')
                const statsRes = await api.getSystemStats()
                if (statsRes.success && statsRes.data) {
                    setMailSlotHardware({
                        enabled: Boolean(statsRes.data.mailslot_enabled),
                        count: Number(statsRes.data.mailslot_count ?? 0),
                    })
                }
            }
        } catch {
            showToast('Network error updating mail slots', 'error')
            void fetchMailSlotConfig()
        }
    }

    const handleKMSSave = async () => {
        setKmsLoading(true)
        try {
            const res = await api.updateKMSConfig(kmsConfig)
            if (res.success) {
                showToast('KMS Configuration Saved', 'success')
                void fetchKMSConfig()
            } else {
                showToast('Failed to save KMS config: ' + (res.error || 'Unknown error'), 'error')
            }
        } catch {
            showToast('Network error saving KMS config', 'error')
        }
        setKmsLoading(false)
    }

    const handleStreamingSave = async () => {
        setStreamingLoading(true)
        try {
            const res = await api.updateStreamingConfig(streamingConfig)
            if (res.success) {
                showToast('Streaming Configuration Saved', 'success')
            } else {
                showToast('Failed to save streaming config: ' + (res.error || 'Unknown error'), 'error')
            }
        } catch {
            showToast('Network error saving streaming config', 'error')
        }
        setStreamingLoading(false)
    }

    const handleRotateKmsKey = () => {
        openConfirm({
            title: 'Rotate Master KMS Key',
            message: 'Are you sure you want to rotate the master encryption key? This only applies to the local key provider.',
            variant: 'warning',
            confirmText: 'Rotate Key',
            onConfirm: async () => {
                try {
                    const res = await api.rotateKmsKey()
                    if (res.success) {
                        showToast('Master encryption key rotated successfully.', 'success')
                    } else {
                        showToast('Rotation failed: ' + (res.error || 'Unknown error'), 'error')
                    }
                } catch {
                    showToast('Network error rotating master key', 'error')
                }
            },
        })
    }

    const handleSyncCatalog = async () => {
        setSyncLoading(true)
        try {
            if (isDemoMode) {
                showToast('Demo Mode: Catalog synced to cloud destinations.', 'info')
            } else {
                const res = await api.syncCatalog()
                if (res.success) {
                    showToast(`Sync successful: ${res.data?.message || 'Done'}`, 'success')
                } else {
                    showToast(`Sync failed: ${res.error || 'Unknown error'}`, 'error')
                }
            }
        } catch (e: unknown) {
            showToast('Sync error: ' + getErrorMessage(e, 'Unknown error'), 'error')
        } finally {
            setSyncLoading(false)
        }
    }

    const handleAddWindow = async (e: React.FormEvent) => {
        e.preventDefault()
        if (!windowName.trim() || !windowStart || !windowEnd) {
            showToast('Window name, start time, and end time are required', 'warning')
            return
        }
        setAddingWindow(true)
        try {
            if (isDemoMode) {
                setWindows(prev => [
                    ...prev,
                    {
                        id: Date.now(),
                        name: windowName.trim(),
                        start_time: windowStart,
                        end_time: windowEnd,
                        recurring: windowRecurring,
                        days: windowRecurring ? windowDays : [],
                    },
                ])
                setWindowName('')
                showToast('Maintenance window added (Demo)', 'success')
                return
            }
            const res = await api.addMaintenanceWindow({
                name: windowName.trim(),
                start_time: windowStart,
                end_time: windowEnd,
                recurring: windowRecurring,
                days: windowRecurring ? windowDays : [],
            })
            if (res.success) {
                setWindowName('')
                showToast('Maintenance window added', 'success')
                void fetchMaintenanceWindows()
            } else {
                showToast(res.error || 'Failed to add maintenance window', 'error')
            }
        } catch (err) {
            showToast(getErrorMessage(err, 'Failed to add maintenance window'), 'error')
        } finally {
            setAddingWindow(false)
        }
    }

    const handleExportConfig = async () => {
        setExportingConfig(true)
        setConfigFeedback(null)
        try {
            if (isDemoMode) {
                setConfigFeedback({ type: 'success', message: 'Demo mode: configuration export simulated.' })
                return
            }
            const res = await api.exportConfig()
            if (res.success) {
                setConfigFeedback({ type: 'success', message: 'Redacted configuration JSON downloaded.' })
                showToast('Configuration exported', 'success')
            } else {
                setConfigFeedback({ type: 'error', message: res.error || 'Configuration export failed' })
            }
        } finally {
            setExportingConfig(false)
        }
    }

    const handleConfigFileSelected = async (file: File | undefined) => {
        if (!file) return
        setConfigFeedback(null)
        try {
            const text = typeof file.text === 'function'
                ? await file.text()
                : await new Promise<string>((resolve, reject) => {
                    const reader = new FileReader()
                    reader.onload = () => resolve(String(reader.result ?? ''))
                    reader.onerror = () => reject(reader.error ?? new Error('Failed to read file'))
                    reader.readAsText(file)
                })
            const parsed = JSON.parse(text) as Record<string, unknown>
            if (!parsed || typeof parsed !== 'object' || !('version' in parsed)) {
                setConfigFeedback({ type: 'error', message: 'Invalid configuration JSON: missing version field.' })
                return
            }

            openConfirm({
                title: 'Import Appliance Configuration',
                message: `Import settings, schedules, tape aliases, and maintenance windows from "${file.name}"? Existing matching settings will be updated.`,
                variant: 'warning',
                confirmText: 'Import Config',
                onConfirm: async () => {
                    setImportingConfig(true)
                    try {
                        if (isDemoMode) {
                            setConfigFeedback({ type: 'success', message: `Demo mode: imported configuration from ${file.name}.` })
                            return
                        }
                        const res = await api.importConfig(parsed)
                        if (res.success) {
                            const importedList = res.data?.imported || []
                            setConfigFeedback({
                                type: 'success',
                                message: `Imported sections: ${importedList.length > 0 ? importedList.join(', ') : 'none'}`,
                            })
                            showToast('Configuration imported', 'success')
                            void fetchMaintenanceWindows()
                        } else {
                            setConfigFeedback({ type: 'error', message: res.error || 'Configuration import failed' })
                        }
                    } finally {
                        setImportingConfig(false)
                    }
                },
            })
        } catch {
            setConfigFeedback({ type: 'error', message: 'Failed to parse configuration file as valid JSON.' })
        } finally {
            if (configInputRef.current) {
                configInputRef.current.value = ''
            }
        }
    }

    const handleScanReclaim = async () => {
        setReclaimLoading(true)
        setReclaimError(null)
        try {
            if (isDemoMode) {
                setReclaimCandidates([
                    { barcode: 'A00125L8', alias: 'Sparse_01', capacity_bytes: 12000000000000, used_bytes: 500000000000, utilization_percent: 4.2 },
                ])
                return
            }
            const res = await api.getReclaimCandidates(reclaimThreshold, 100)
            if (res.success && res.data) {
                setReclaimCandidates(res.data.candidates || [])
                setSelectedReclaimSources([])
            } else {
                setReclaimError(res.error || 'Failed to load reclaim candidates')
            }
        } catch (err) {
            setReclaimError(getErrorMessage(err, 'Failed to load reclaim candidates'))
        } finally {
            setReclaimLoading(false)
        }
    }

    const eligibleDestTapes = tapes.filter(
        t => isEligibleDataTape(t, 'write') && !selectedReclaimSources.includes(t.barcode)
    )

    const handleStartReclaim = () => {
        if (selectedReclaimSources.length === 0 || !reclaimDestBarcode) return
        openConfirm({
            title: 'Start Tape Reclamation',
            message: `Consolidate active files from ${selectedReclaimSources.join(', ')} onto ${reclaimDestBarcode}?`,
            variant: 'warning',
            confirmText: 'Start Reclaim',
            onConfirm: async () => {
                setStartingReclaim(true)
                try {
                    if (isDemoMode) {
                        showToast(`Demo mode: reclaim queued onto ${reclaimDestBarcode}`, 'info')
                        return
                    }
                    const res = await api.startReclaimJob(selectedReclaimSources, reclaimDestBarcode)
                    if (res.success) {
                        showToast(`Reclaim job #${res.data?.job_id ?? ''} started`, 'success')
                        setSelectedReclaimSources([])
                    } else {
                        showToast(res.error || 'Failed to start reclaim job', 'error')
                    }
                } catch (err) {
                    showToast(getErrorMessage(err, 'Failed to start reclaim job'), 'error')
                } finally {
                    setStartingReclaim(false)
                }
            },
        })
    }

    return (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
            {/* Catalog Management */}
            <div className="bg-[#121214] border border-[#27272a] rounded p-6">
                <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em] mb-4">Catalog Operations</h3>
                <p className="text-[10px] text-[#a1a1aa] mb-6">
                    Manage the internal file catalog database. Regular exports are recommended for disaster recovery.
                </p>

                <div className="space-y-3">
                    <button
                        type="button"
                        onClick={() => onOpenExportModal(tapes)}
                        className="w-full py-3 bg-[#18181b] hover:bg-[#27272a] border border-[#27272a] text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center justify-center gap-2 transition-all"
                    >
                        <AppIcon name="save" className="text-sm" />
                        Export Catalog to Tape
                    </button>
                    <button
                        type="button"
                        onClick={handleSyncCatalog}
                        disabled={syncLoading}
                        className={cn(
                            "w-full py-3 border border-primary/20 bg-primary/10 hover:bg-primary/20 text-primary font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center justify-center gap-2 transition-all",
                            syncLoading && "opacity-50"
                        )}
                    >
                        {syncLoading ? <Loader2 className="size-4 animate-spin" /> : <AppIcon name="cloud_upload" className="text-sm" />}
                        Cloud Replication
                    </button>
                </div>
            </div>

            {/* Library Configuration */}
            <div className="bg-[#121214] border border-[#27272a] rounded p-6">
                <div className="flex items-center justify-between mb-4">
                    <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Library Configuration</h3>
                    {mailSlotLoading && <Loader2 className="size-3 animate-spin text-primary" />}
                </div>
                <div className="space-y-4">
                    <div className="p-3 bg-[#18181b] rounded border border-[#27272a]">
                        <div className="flex items-center justify-between mb-2">
                            <div className="flex-1 pr-4">
                                <span className="block text-[10px] font-bold text-white uppercase tracking-wider mb-1">
                                    Mail Slots (Import/Export)
                                </span>
                                <span className="block text-[10px] text-[#a1a1aa] leading-tight">
                                    Configured: <strong className="text-white">{mailSlotConfig.enabled ? 'Enabled' : 'Disabled'}</strong>
                                    {mailSlotHardware && (
                                        <>
                                            {' · '}Hardware Effective:{' '}
                                            <strong className={mailSlotHardware.enabled && mailSlotHardware.count > 0 ? 'text-primary' : 'text-amber-300'}>
                                                {mailSlotHardware.enabled && mailSlotHardware.count > 0
                                                    ? `${mailSlotHardware.count} active mail slot(s)`
                                                    : 'Disabled (0 mail slots detected on library)'}
                                            </strong>
                                        </>
                                    )}
                                </span>
                            </div>
                            <label className="flex items-center cursor-pointer group shrink-0">
                                <div className="relative">
                                    <input
                                        type="checkbox"
                                        className="sr-only peer"
                                        checked={mailSlotConfig.enabled}
                                        onChange={(e) => handleUpdateMailSlotConfig({ enabled: e.target.checked })}
                                    />
                                    <div className="w-9 h-5 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                                    <div className="absolute left-1 top-1 bg-white w-3 h-3 rounded-full transition-all peer-checked:left-5"></div>
                                </div>
                            </label>
                        </div>

                        {mailSlotConfig.enabled && (
                            <div className="mt-4 pt-4 border-t border-[#27272a] space-y-4 animate-in fade-in slide-in-from-top-2">
                                <div className="flex items-center justify-between">
                                    <div className="flex-1 pr-4">
                                        <span className="block text-[10px] font-bold text-white uppercase tracking-wider mb-1">
                                            Auto-Detect Slots
                                        </span>
                                        <span className="block text-[9px] text-[#a1a1aa] leading-tight">
                                            Identify mail slots via SCSI Element Geometry descriptors (recommended)
                                        </span>
                                    </div>
                                    <label className="flex items-center cursor-pointer group shrink-0">
                                        <div className="relative">
                                            <input
                                                type="checkbox"
                                                className="sr-only peer"
                                                checked={mailSlotConfig.auto_detect}
                                                onChange={(e) => handleUpdateMailSlotConfig({ auto_detect: e.target.checked })}
                                            />
                                            <div className="w-9 h-5 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                                            <div className="absolute left-1 top-1 bg-white w-3 h-3 rounded-full transition-all peer-checked:left-5"></div>
                                        </div>
                                    </label>
                                </div>

                                {!mailSlotConfig.auto_detect && (
                                    <div className="flex items-center justify-between pt-2 animate-in fade-in slide-in-from-top-1">
                                        <div className="flex-1 pr-4">
                                            <span className="block text-[10px] font-bold text-white uppercase tracking-wider mb-1">
                                                Start Index (Manual)
                                            </span>
                                            <span className="block text-[9px] text-[#a1a1aa] leading-tight">
                                                Slots from this index to the end will be treated as mail slots
                                            </span>
                                        </div>
                                        <div className="flex items-center gap-2">
                                            <input
                                                type="number"
                                                min="1"
                                                max="1000"
                                                value={mailSlotConfig.manual_index || ""}
                                                placeholder="e.g. 24"
                                                onChange={(e) => {
                                                    const val = parseInt(e.target.value, 10)
                                                    if (!isNaN(val)) setMailSlotConfig({ ...mailSlotConfig, manual_index: val })
                                                }}
                                                onBlur={(e) => {
                                                    const val = parseInt(e.target.value, 10)
                                                    void handleUpdateMailSlotConfig({ manual_index: isNaN(val) ? undefined : val })
                                                }}
                                                className="w-20 bg-black/40 border border-[#27272a] rounded text-[10px] text-white px-3 py-1 outline-none font-mono focus:border-primary/50"
                                            />
                                        </div>
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                </div>
            </div>

            {/* Maintenance Windows */}
            <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-4">
                <div className="flex items-center justify-between">
                    <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Maintenance Windows</h3>
                    {windowsLoading && <Loader2 className="size-3 animate-spin text-primary" />}
                </div>
                <p className="text-[10px] text-[#a1a1aa]">
                    Define quiet windows for housekeeping and scheduled non-backup operations.
                </p>

                <div className="space-y-2 max-h-40 overflow-y-auto custom-scrollbar">
                    {windows.length === 0 ? (
                        <div className="p-3 rounded bg-[#18181b] border border-[#27272a] text-[10px] text-[#a1a1aa]">
                            No maintenance windows configured.
                        </div>
                    ) : (
                        windows.map((win, idx) => (
                            <div key={win.id ?? idx} className="p-3 rounded bg-[#18181b] border border-[#27272a] flex items-center justify-between gap-3">
                                <div>
                                    <div className="text-xs font-bold text-white">{win.name}</div>
                                    <div className="text-[10px] font-mono text-[#a1a1aa]">
                                        {win.start_time} – {win.end_time}
                                        {win.recurring ? ' · Recurring' : ' · One-time'}
                                    </div>
                                </div>
                                {Array.isArray(win.days) && win.days.length > 0 && (
                                    <div className="flex gap-1 flex-wrap">
                                        {win.days.map((d) => (
                                            <span key={String(d)} className="px-1.5 py-0.5 rounded bg-primary/10 text-primary text-[9px] font-mono">
                                                {WEEK_DAYS.find((wd) => wd.id === Number(d))?.label ?? String(d)}
                                            </span>
                                        ))}
                                    </div>
                                )}
                            </div>
                        ))
                    )}
                </div>

                {canModifyWindows && (
                    <form onSubmit={handleAddWindow} className="pt-3 border-t border-[#27272a] space-y-3">
                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                            <input
                                type="text"
                                value={windowName}
                                onChange={(e) => setWindowName(e.target.value)}
                                placeholder="Window name"
                                aria-label="Maintenance window name"
                                className="bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs text-white focus:border-primary/50 outline-none"
                            />
                            <input
                                type="time"
                                value={windowStart}
                                onChange={(e) => setWindowStart(e.target.value)}
                                aria-label="Maintenance start time"
                                className="bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none"
                            />
                            <input
                                type="time"
                                value={windowEnd}
                                onChange={(e) => setWindowEnd(e.target.value)}
                                aria-label="Maintenance end time"
                                className="bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none"
                            />
                        </div>
                        <div className="flex items-center justify-between flex-wrap gap-2">
                            <label className="flex items-center gap-2 text-[10px] text-[#a1a1aa] uppercase tracking-wider cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={windowRecurring}
                                    onChange={(e) => setWindowRecurring(e.target.checked)}
                                />
                                Recurring
                            </label>
                            {windowRecurring && (
                                <div className="flex gap-1 flex-wrap">
                                    {WEEK_DAYS.map((day) => {
                                        const active = windowDays.includes(day.id)
                                        return (
                                            <button
                                                type="button"
                                                key={day.id}
                                                onClick={() =>
                                                    setWindowDays((prev) =>
                                                        prev.includes(day.id)
                                                            ? prev.filter((d) => d !== day.id)
                                                            : [...prev, day.id]
                                                    )
                                                }
                                                className={cn(
                                                    "px-2 py-0.5 rounded text-[9px] font-mono border transition-colors",
                                                    active
                                                        ? "bg-primary/15 border-primary text-primary"
                                                        : "bg-[#18181b] border-[#27272a] text-[#a1a1aa]"
                                                )}
                                            >
                                                {day.label}
                                            </button>
                                        )
                                    })}
                                </div>
                            )}
                            <button
                                type="submit"
                                disabled={addingWindow || !windowName.trim()}
                                className="px-4 py-1.5 bg-primary hover:bg-green-400 text-black font-bold rounded text-[10px] uppercase tracking-wider disabled:opacity-50"
                            >
                                {addingWindow ? 'Adding...' : 'Add Window'}
                            </button>
                        </div>
                    </form>
                )}
            </div>

            {/* System Logs & Viewer */}
            <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-4">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                    <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">System Logs</h3>
                    {logStats && (
                        <span className="text-[10px] font-mono text-[#a1a1aa]">
                            Buffered: {String(logStats.total_in_memory ?? logEntries.length)}
                        </span>
                    )}
                </div>

                <div className="flex items-center justify-between p-3 bg-[#18181b] rounded border border-[#27272a]">
                    <label htmlFor="log-retention-select" className="text-[10px] text-[#a1a1aa] uppercase tracking-wider">
                        Manual Log Cleanup (One-Shot)
                    </label>
                    <select
                        id="log-retention-select"
                        value={logRetentionSelection}
                        onChange={(e) => {
                            const days = e.target.value
                            if (!days) return
                            setLogRetentionSelection(days)
                            openConfirm({
                                title: 'Run One-Shot Log Cleanup',
                                message: days === '0'
                                    ? 'Purge ALL system logs now? This is a one-shot manual cleanup and cannot be undone.'
                                    : `Delete system logs older than ${days} days now? This runs a one-shot cleanup and does not configure recurring auto-pruning.`,
                                variant: days === '0' ? 'danger' : 'warning',
                                confirmText: days === '0' ? 'Purge Logs' : 'Run Cleanup',
                                onCancel: () => setLogRetentionSelection(''),
                                onConfirm: async () => {
                                    if (isDemoMode) {
                                        showToast('Demo Mode: Logs would be cleaned up.', 'info')
                                    } else {
                                        const res = await api.cleanupLogs(Number(days))
                                        if (res.success) {
                                            showToast(`Cleanup complete (${res.data?.deleted_count ?? 0} entries removed)`, 'success')
                                            void fetchLogs()
                                        } else {
                                            showToast('Cleanup failed: ' + (res.error || 'Unknown error'), 'error')
                                        }
                                    }
                                    setLogRetentionSelection('')
                                },
                            })
                        }}
                        className="bg-black/40 border border-[#27272a] rounded text-[11px] text-white px-2.5 py-1 outline-none cursor-pointer hover:border-primary/50 transition-colors"
                    >
                        <option value="">Select cleanup window...</option>
                        <option value="7">Keep 7 Days</option>
                        <option value="30">Keep 30 Days</option>
                        <option value="90">Keep 90 Days</option>
                        <option value="365">Keep 1 Year</option>
                        <option value="0">Purge All Logs</option>
                    </select>
                </div>

                {/* Filterable Log Viewer */}
                <div className="space-y-2 border-t border-[#27272a] pt-3">
                    <div className="flex items-center gap-2 flex-wrap">
                        <select
                            aria-label="Filter log level"
                            value={logLevel}
                            onChange={(e) => { setLogLevel(e.target.value); setLogPage(0) }}
                            className="bg-black/40 border border-[#27272a] rounded text-[10px] font-mono text-white px-2.5 py-1.5 outline-none"
                        >
                            <option value="all">All Levels</option>
                            <option value="info">Info</option>
                            <option value="warning">Warning</option>
                            <option value="error">Error</option>
                        </select>
                        <input
                            type="text"
                            aria-label="Filter log category"
                            value={logCategory}
                            onChange={(e) => { setLogCategory(e.target.value); setLogPage(0) }}
                            placeholder="Category (e.g. system, tape)"
                            className="flex-1 min-w-[140px] bg-black/40 border border-[#27272a] rounded text-[10px] font-mono text-white px-2.5 py-1.5 outline-none"
                        />
                        <button
                            type="button"
                            onClick={() => void fetchLogs()}
                            className="px-3 py-1.5 rounded bg-[#18181b] border border-[#27272a] text-[10px] font-bold uppercase text-[#a1a1aa] hover:text-white"
                        >
                            Refresh
                        </button>
                    </div>

                    {logsError ? (
                        <div role="alert" className="p-2 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-[10px]">
                            {logsError}
                        </div>
                    ) : (
                        <div className="bg-black rounded border border-[#27272a] max-h-48 overflow-y-auto custom-scrollbar divide-y divide-[#27272a]/50 font-mono text-[10px]">
                            {logsLoading ? (
                                <div className="p-3 text-[#a1a1aa] text-center">Loading system logs...</div>
                            ) : logEntries.length === 0 ? (
                                <div className="p-3 text-[#a1a1aa] text-center">No matching log entries</div>
                            ) : (
                                logEntries.map((entry, idx) => (
                                    <div key={entry.id ?? idx} className="px-3 py-1.5 flex items-start gap-2">
                                        <span className="text-[#71717a] shrink-0">
                                            {entry.timestamp || entry.created_at ? formatLocalTimestamp(entry.timestamp || entry.created_at) : '--'}
                                        </span>
                                        <span className={cn(
                                            "uppercase font-bold shrink-0",
                                            entry.level === 'error' ? 'text-destructive-text' : entry.level === 'warning' ? 'text-amber-300' : 'text-primary'
                                        )}>
                                            [{entry.level || 'info'}]
                                        </span>
                                        {entry.category && (
                                            <span className="text-[#a1a1aa] shrink-0">({entry.category})</span>
                                        )}
                                        <span className="text-white/90 break-all">{entry.message}</span>
                                    </div>
                                ))
                            )}
                        </div>
                    )}

                    <div className="flex items-center justify-between text-[10px] font-mono text-[#a1a1aa]">
                        <span>Page {logPage + 1}</span>
                        <div className="flex gap-2">
                            <button
                                type="button"
                                disabled={logPage === 0}
                                onClick={() => setLogPage((p) => Math.max(0, p - 1))}
                                className="px-2.5 py-1 rounded bg-[#18181b] border border-[#27272a] disabled:opacity-30"
                            >
                                Prev
                            </button>
                            <button
                                type="button"
                                disabled={logEntries.length < logPageSize}
                                onClick={() => setLogPage((p) => p + 1)}
                                className="px-2.5 py-1 rounded bg-[#18181b] border border-[#27272a] disabled:opacity-30"
                            >
                                Next
                            </button>
                        </div>
                    </div>
                </div>

                <button
                    type="button"
                    onClick={() => {
                        openConfirm({
                            title: 'Clear All Logs',
                            message: 'Are you sure you want to clear ALL system logs? This action cannot be undone.',
                            variant: 'danger',
                            confirmText: 'Clear Logs',
                            onConfirm: async () => {
                                if (isDemoMode) {
                                    showToast('Demo Mode: All logs would be cleared.', 'info')
                                } else {
                                    const res = await api.cleanupLogs(0)
                                    if (res.success) {
                                        showToast(`Logs cleared (${res.data?.deleted_count ?? 0} entries deleted)`, 'success')
                                        void fetchLogs()
                                    } else {
                                        showToast('Failed to clear logs: ' + (res.error || 'Unknown error'), 'error')
                                    }
                                }
                            },
                        })
                    }}
                    className="w-full py-3 bg-destructive/15 border border-destructive/30 text-destructive-text hover:bg-destructive hover:text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center justify-center gap-2 transition-all"
                >
                    <AppIcon name="delete_forever" className="text-sm" />
                    Clear System Logs
                </button>
            </div>

            {/* Configuration Export / Import (Admin Only) */}
            {isAdmin && (
                <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-4">
                    <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Configuration Export / Import</h3>
                    <p className="text-[10px] text-[#a1a1aa]">
                        Download a redacted JSON snapshot of appliance settings, schedules, aliases, and maintenance windows, or restore from an exported JSON bundle.
                    </p>
                    {configFeedback && (
                        <div
                            role={configFeedback.type === 'error' ? 'alert' : 'status'}
                            className={cn(
                                "p-3 rounded border text-xs",
                                configFeedback.type === 'error'
                                    ? "bg-destructive/15 border-destructive/30 text-destructive-text"
                                    : "bg-primary/10 border-primary/30 text-primary"
                            )}
                        >
                            {configFeedback.message}
                        </div>
                    )}
                    <div className="flex flex-wrap gap-3">
                        <button
                            type="button"
                            onClick={() => void handleExportConfig()}
                            disabled={exportingConfig}
                            className="flex-1 min-w-[160px] py-3 px-4 bg-[#18181b] hover:bg-[#27272a] border border-[#27272a] text-white font-bold rounded text-[10px] uppercase tracking-[0.18em] flex items-center justify-center gap-2 disabled:opacity-50"
                        >
                            <AppIcon name="download" className="text-sm" />
                            {exportingConfig ? 'Exporting...' : 'Export Config JSON'}
                        </button>
                        <input
                            ref={configInputRef}
                            type="file"
                            accept=".json,application/json"
                            aria-label="Import configuration JSON file"
                            onChange={(e) => void handleConfigFileSelected(e.target.files?.[0])}
                            className="hidden"
                        />
                        <button
                            type="button"
                            onClick={() => configInputRef.current?.click()}
                            disabled={importingConfig}
                            className="flex-1 min-w-[160px] py-3 px-4 bg-primary/10 hover:bg-primary/20 border border-primary/30 text-primary font-bold rounded text-[10px] uppercase tracking-[0.18em] flex items-center justify-center gap-2 disabled:opacity-50"
                        >
                            <AppIcon name="upload_file" className="text-sm" />
                            {importingConfig ? 'Importing...' : 'Import Config JSON'}
                        </button>
                    </div>
                </div>
            )}

            {/* Tape Reclamation (Admin Only) */}
            {isAdmin && (
                <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-4">
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                        <div>
                            <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Tape Reclamation</h3>
                            <p className="text-[10px] text-[#a1a1aa] mt-1">
                                Consolidate sparse cartridges onto a single destination tape.
                            </p>
                        </div>
                        <div className="flex items-center gap-2">
                            <label htmlFor="reclaim-threshold-input" className="text-[10px] text-[#a1a1aa] font-mono uppercase">
                                Max Util %
                            </label>
                            <input
                                id="reclaim-threshold-input"
                                type="number"
                                min={1}
                                max={95}
                                value={reclaimThreshold}
                                onChange={(e) => setReclaimThreshold(Number(e.target.value) || 50)}
                                className="w-16 bg-black/40 border border-[#27272a] rounded px-2 py-1 text-xs font-mono text-white"
                            />
                            <button
                                type="button"
                                onClick={() => void handleScanReclaim()}
                                disabled={reclaimLoading}
                                className="px-3 py-1.5 bg-[#18181b] hover:bg-[#27272a] border border-[#27272a] text-white font-bold rounded text-[10px] uppercase tracking-wider disabled:opacity-50"
                            >
                                {reclaimLoading ? 'Scanning...' : 'Find Candidates'}
                            </button>
                        </div>
                    </div>

                    {reclaimError && (
                        <div role="alert" className="p-2.5 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs">
                            {reclaimError}
                        </div>
                    )}

                    {reclaimCandidates.length > 0 ? (
                        <div className="space-y-3">
                            <div className="max-h-40 overflow-y-auto custom-scrollbar divide-y divide-[#27272a] border border-[#27272a] rounded bg-black/30">
                                {reclaimCandidates.map((cand) => {
                                    const checked = selectedReclaimSources.includes(cand.barcode)
                                    return (
                                        <label
                                            key={cand.barcode}
                                            className="flex items-center justify-between gap-3 px-3 py-2 text-xs cursor-pointer hover:bg-white/[0.02]"
                                        >
                                            <div className="flex items-center gap-2">
                                                <input
                                                    type="checkbox"
                                                    checked={checked}
                                                    onChange={() =>
                                                        setSelectedReclaimSources((prev) =>
                                                            prev.includes(cand.barcode)
                                                                ? prev.filter((b) => b !== cand.barcode)
                                                                : [...prev, cand.barcode]
                                                        )
                                                    }
                                                />
                                                <span className="font-mono font-bold text-white">{cand.barcode}</span>
                                                {cand.alias && <span className="text-[10px] text-[#a1a1aa]">({cand.alias})</span>}
                                            </div>
                                            <span className="font-mono text-[10px] text-[#a1a1aa]">
                                                {cand.utilization_percent !== undefined ? `${Number(cand.utilization_percent).toFixed(1)}% used` : formatStorageBytes(cand.used_bytes || 0)}
                                            </span>
                                        </label>
                                    )
                                })}
                            </div>
                            <div className="flex items-center gap-2 flex-wrap">
                                <select
                                    aria-label="Reclamation destination tape"
                                    value={reclaimDestBarcode}
                                    onChange={(e) => setReclaimDestBarcode(e.target.value)}
                                    className="flex-1 min-w-[160px] bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white"
                                >
                                    <option value="">Select destination tape...</option>
                                    {eligibleDestTapes.map((t) => (
                                        <option key={t.barcode} value={t.barcode}>
                                            {t.barcode} {t.alias ? `(${t.alias})` : ''}
                                        </option>
                                    ))}
                                </select>
                                <button
                                    type="button"
                                    onClick={handleStartReclaim}
                                    disabled={startingReclaim || selectedReclaimSources.length === 0 || !reclaimDestBarcode}
                                    className="px-4 py-2 bg-primary hover:bg-green-400 text-black font-bold rounded text-[10px] uppercase tracking-wider disabled:opacity-50"
                                >
                                    {startingReclaim ? 'Starting...' : 'Start Reclaim'}
                                </button>
                            </div>
                        </div>
                    ) : (
                        <div className="p-3 rounded bg-[#18181b] border border-[#27272a] text-[10px] text-[#a1a1aa]">
                            Click Find Candidates to identify sparse tapes eligible for consolidation.
                        </div>
                    )}
                </div>
            )}

            {/* Key Management System */}
            <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-6 relative overflow-hidden">
                <div className="absolute top-0 right-0 w-24 h-24 bg-gradient-to-br from-transparent to-primary/5 pointer-events-none"></div>
                <div className="flex items-center justify-between border-b border-[#27272a] pb-4">
                    <div>
                        <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Key Management</h3>
                        <p className="text-[10px] text-[#a1a1aa] mt-1 font-bold uppercase tracking-wider">Encryption Key Provider</p>
                    </div>
                    <div className={cn(
                        "px-2 py-1 rounded border text-[9px] font-bold uppercase tracking-widest",
                        kmsConfig.type === 'vault' ? "bg-primary/10 text-primary border-primary/20" : "bg-[#27272a] text-[#a1a1aa] border-[#3f3f46]"
                    )}>
                        {kmsConfig.type}
                    </div>
                </div>

                <div className="space-y-4">
                    <div className="p-3 rounded bg-[#18181b] border border-[#27272a]">
                        <label className="flex items-center justify-between cursor-pointer group">
                            <span className="text-[10px] font-bold text-[#a1a1aa] group-hover:text-white uppercase tracking-widest transition-colors">
                                Enable Vault Provider
                            </span>
                            <div className="relative">
                                <input
                                    type="checkbox"
                                    className="sr-only peer"
                                    checked={kmsConfig.type === 'vault'}
                                    onChange={(e) => setKmsConfig({ ...kmsConfig, type: e.target.checked ? 'vault' : 'local' })}
                                />
                                <div className="w-9 h-5 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                                <div className="absolute left-1 top-1 bg-white w-3 h-3 rounded-full transition-all peer-checked:left-5"></div>
                            </div>
                        </label>
                    </div>

                    {kmsConfig.type === 'vault' && (
                        <div className="space-y-4 animate-in fade-in slide-in-from-top-2">
                            {kmsStatus?.type === 'VaultKeyProvider' && kmsStatus?.available ? (
                                <div className="p-3 bg-primary/10 border border-primary/20 rounded flex items-center gap-3">
                                    <AppIcon name="security" className="text-primary text-lg" />
                                    <div className="flex-1">
                                        <p className="text-[10px] font-bold text-white uppercase tracking-wider">Vault Integration Verified and Secure</p>
                                        <p className="text-[9px] text-[#a1a1aa] mt-0.5">Active HashiCorp Vault KMS connection passed health check.</p>
                                    </div>
                                </div>
                            ) : (
                                <div className="p-3 bg-amber-500/10 border border-amber-500/20 rounded flex items-center gap-3">
                                    <AppIcon name="warning" className="text-amber-400 text-lg" />
                                    <div className="flex-1">
                                        <p className="text-[10px] font-bold text-amber-300 uppercase tracking-wider">Vault Unsaved or Unverified</p>
                                        <p className="text-[9px] text-[#a1a1aa] mt-0.5">
                                            {kmsStatus?.error
                                                ? `Last Vault health check failed: ${kmsStatus.error}`
                                                : 'Enter Vault address and token, then save configuration to verify connectivity.'}
                                        </p>
                                    </div>
                                </div>
                            )}
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Vault Address</label>
                                <input
                                    type="text"
                                    value={kmsConfig.vault_addr}
                                    onChange={(e) => setKmsConfig({ ...kmsConfig, vault_addr: e.target.value })}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none"
                                    placeholder="http://127.0.0.1:8200"
                                />
                            </div>
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Mount Path</label>
                                <input
                                    type="text"
                                    value={kmsConfig.mount_path}
                                    onChange={(e) => setKmsConfig({ ...kmsConfig, mount_path: e.target.value })}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none"
                                    placeholder="secret"
                                />
                            </div>
                            <div className="space-y-2">
                                <div className="flex justify-between">
                                    <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Vault Token</label>
                                    {kmsConfig.vault_token_configured && (
                                        <span className="text-[9px] text-primary uppercase tracking-wider font-bold">Configured</span>
                                    )}
                                </div>
                                <input
                                    type="password"
                                    value={kmsConfig.vault_token}
                                    onChange={(e) => setKmsConfig({ ...kmsConfig, vault_token: e.target.value })}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none tracking-[0.2em]"
                                    placeholder={kmsConfig.vault_token_configured ? "••••••••" : "Unset"}
                                />
                            </div>
                        </div>
                    )}

                    {kmsConfig.type === 'local' && (
                        <div className="pt-4 border-t border-[#27272a]">
                            <p className="text-[10px] text-[#a1a1aa] mb-4">
                                Rotate the local master key. Existing backups remain readable with their specific keys protected by the previous master key, which is kept in the key history.
                            </p>
                            <button
                                type="button"
                                onClick={handleRotateKmsKey}
                                className="w-full py-3 bg-[#18181b] hover:bg-[#27272a] border border-[#27272a] text-white font-bold rounded text-[10px] uppercase tracking-[0.2em] flex items-center justify-center gap-2 transition-all group"
                            >
                                <AppIcon name="sync" className="text-sm text-primary group-hover:rotate-180 transition-transform duration-500" />
                                Rotate Local Master Key
                            </button>
                        </div>
                    )}

                    <div className="flex justify-end pt-2">
                        <button
                            type="button"
                            onClick={handleKMSSave}
                            disabled={kmsLoading}
                            className={cn(
                                "px-6 py-2 bg-primary hover:bg-green-400 text-black font-bold rounded text-[10px] uppercase tracking-[0.2em] shadow-[0_4px_12px_rgba(25,230,100,0.2)] transition-all flex items-center gap-2",
                                kmsLoading && "opacity-50 cursor-not-allowed"
                            )}
                        >
                            <AppIcon name="save" className="text-sm" />
                            {kmsLoading ? 'Saving...' : 'Save Configuration'}
                        </button>
                    </div>
                </div>
            </div>

            {/* Performance Tuning */}
            <div className="bg-[#121214] border border-[#27272a] rounded p-6 space-y-6 relative overflow-hidden">
                <div className="flex items-center justify-between border-b border-[#27272a] pb-4">
                    <div>
                        <h3 className="text-xs font-bold text-white uppercase tracking-[0.25em]">Performance Tuning</h3>
                        <p className="text-[10px] text-[#a1a1aa] mt-1 font-bold uppercase tracking-wider">Streaming Pipeline (Beta)</p>
                    </div>
                    <span className="bg-warning/10 text-warning border border-warning/20 px-2 py-0.5 rounded text-[8px] font-bold uppercase tracking-widest">
                        Experimental
                    </span>
                </div>

                <div className="space-y-4">
                    <div className="p-3 rounded bg-[#18181b] border border-[#27272a]">
                        <label className="flex items-center justify-between cursor-pointer group">
                            <span className="text-[10px] font-bold text-[#a1a1aa] group-hover:text-white uppercase tracking-widest transition-colors">
                                Enable Streaming Backup
                            </span>
                            <div className="relative">
                                <input
                                    type="checkbox"
                                    className="sr-only peer"
                                    checked={streamingConfig.enabled}
                                    onChange={(e) => setStreamingConfig({ ...streamingConfig, enabled: e.target.checked })}
                                />
                                <div className="w-9 h-5 bg-[#27272a] rounded-full peer peer-checked:bg-primary transition-all"></div>
                                <div className="absolute left-1 top-1 bg-white w-3 h-3 rounded-full transition-all peer-checked:left-5"></div>
                            </div>
                        </label>
                    </div>

                    {streamingConfig.enabled && (
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 animate-in fade-in slide-in-from-top-2">
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Max Queue Size (GB)</label>
                                <input
                                    type="number"
                                    value={streamingConfig.max_queue_size_gb}
                                    onChange={(e) => setStreamingConfig({ ...streamingConfig, max_queue_size_gb: Number(e.target.value) })}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none"
                                />
                            </div>
                            <div className="space-y-2">
                                <label className="text-[9px] font-bold text-[#a1a1aa] uppercase tracking-widest px-1">Producer Threads</label>
                                <input
                                    type="number"
                                    value={streamingConfig.producer_threads}
                                    onChange={(e) => setStreamingConfig({ ...streamingConfig, producer_threads: Number(e.target.value) })}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-xs font-mono text-white focus:border-primary/50 outline-none"
                                />
                            </div>
                        </div>
                    )}

                    <div className="flex justify-end pt-2">
                        <button
                            type="button"
                            onClick={handleStreamingSave}
                            disabled={streamingLoading}
                            className={cn(
                                "px-6 py-2 bg-primary hover:bg-green-400 text-black font-bold rounded text-[10px] uppercase tracking-[0.2em] shadow-[0_4px_12px_rgba(25,230,100,0.2)] transition-all flex items-center gap-2",
                                streamingLoading && "opacity-50 cursor-not-allowed"
                            )}
                        >
                            <AppIcon name="save" className="text-sm" />
                            {streamingLoading ? 'Saving...' : 'Save Settings'}
                        </button>
                    </div>
                </div>
            </div>
        </div>
    )
}
