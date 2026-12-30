import { useState, useEffect, useCallback } from "react"
import { api } from "@/lib/api"
import { cn } from "@/lib/utils"
import { useDemoMode } from "@/lib/demoModeData"
import { getDisplayTimeZone } from "@/lib/format"
import {
    buildCronFromForm,
    getSourceType,
    isScheduleSupportedSource,
    parseCronToForm,
    ScheduleFrequency,
} from "@/lib/schedule"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"

export interface EditableSchedule {
    id: string | number
    name?: string
    job_type?: string
    source_id?: string | number
    compression?: string
    cron?: string
    archival_policy?: string
    confirm_archive_delete?: boolean
    backup_mode?: string
    bandwidth_limit_mibps?: number | null
}

interface ScheduleSourceOption {
    id: number | string
    name: string
    source_type?: string
    type?: string
    config?: Record<string, unknown>
}

export interface ScheduleFormModalProps {
    mode: 'create' | 'edit'
    isOpen: boolean
    onClose: () => void
    onSuccess: () => void
    schedule?: EditableSchedule | null
}

export default function ScheduleFormModal({
    mode,
    isOpen,
    onClose,
    onSuccess,
    schedule = null,
}: ScheduleFormModalProps) {
    const { isDemoMode } = useDemoMode()
    const isEdit = mode === 'edit'
    const prefix = isEdit ? 'edit-sched' : 'create-sched'

    const [name, setName] = useState('')
    const [jobType, setJobType] = useState<'backup' | 'archive'>('backup')
    const [confirmArchiveDelete, setConfirmArchiveDelete] = useState(false)
    const [sources, setSources] = useState<ScheduleSourceOption[]>([])
    const [selectedSourceId, setSelectedSourceId] = useState<string>('')
    const [compression, setCompression] = useState('none')
    const [bandwidthLimit, setBandwidthLimit] = useState('')
    const [frequency, setFrequency] = useState<ScheduleFrequency>('daily')
    const [time, setTime] = useState('02:00')
    const [dayOfWeek, setDayOfWeek] = useState('mon')
    const [customCron, setCustomCron] = useState('0 2 * * *')
    const [isSubmitting, setIsSubmitting] = useState(false)
    const [error, setError] = useState('')

    const fetchSources = useCallback(async () => {
        if (isDemoMode) {
            setSources([
                { id: 1, name: 'Production Share', source_type: 'smb', type: 'smb', config: { path: '//nas-01/production' } },
                { id: 2, name: 'Media Assets', source_type: 's3', type: 's3', config: { bucket: 'corporate-media-assets' } },
            ])
            return
        }
        try {
            const res = await api.getSources()
            if (res.success && res.data) {
                setSources(res.data.sources || [])
            }
        } catch (err) {
            console.error("Failed to fetch sources", err)
        }
    }, [isDemoMode])

    const resetCreate = useCallback(() => {
        setName('')
        setJobType('backup')
        setConfirmArchiveDelete(false)
        setSelectedSourceId('')
        setFrequency('daily')
        setTime('02:00')
        setDayOfWeek('mon')
        setCustomCron('0 2 * * *')
        setCompression('none')
        setBandwidthLimit('')
        setError('')
    }, [])

    useEffect(() => {
        if (!isOpen) return
        void fetchSources()
        if (isEdit && schedule) {
            setName(schedule.name || '')
            const jt = (schedule.job_type || 'backup') === 'archive' ? 'archive' : 'backup'
            setJobType(jt)
            setConfirmArchiveDelete(jt === 'archive')
            setSelectedSourceId(schedule.source_id ? String(schedule.source_id) : '')
            setCompression(schedule.compression || 'none')
            setBandwidthLimit(schedule.bandwidth_limit_mibps ? String(schedule.bandwidth_limit_mibps) : '')
            const parsed = parseCronToForm(schedule.cron)
            setFrequency(parsed.frequency)
            setTime(parsed.time)
            setDayOfWeek(parsed.dayOfWeek)
            setCustomCron(parsed.customCron)
            setError('')
        } else if (!isEdit) {
            resetCreate()
        }
    }, [isOpen, isEdit, schedule, fetchSources, resetCreate])

    const handleClose = () => {
        if (!isEdit) {
            resetCreate()
        }
        onClose()
    }

    const selectedSource = sources.find((s) => String(s.id) === String(selectedSourceId))
    const selectedSourceSupported = selectedSource ? isScheduleSupportedSource(selectedSource) : true

    const handleSubmit = async () => {
        if (!name.trim() || !selectedSourceId) {
            setError(isEdit ? 'Please fill in all required fields' : 'Please enter a schedule name and select an eligible source')
            return
        }
        if (!selectedSourceSupported) {
            setError(`Scheduled jobs support SMB, local, and NFS sources; "${selectedSource?.name}" (${getSourceType(selectedSource)}) is unsupported.`)
            return
        }
        if (jobType === 'archive' && !confirmArchiveDelete) {
            setError('Please confirm the Archive policy acknowledgment (automatic source deletion is disabled; source files are retained with warnings for manual cleanup).')
            return
        }

        setIsSubmitting(true)
        setError('')

        try {
            const parsedBw = bandwidthLimit.trim() ? Number(bandwidthLimit.trim()) : null
            if (parsedBw !== null && (!Number.isFinite(parsedBw) || (parsedBw !== 0 && (parsedBw < 1 || parsedBw > 10000)))) {
                setError('Bandwidth limit must be between 1 and 10000 MiB/s (or blank for unlimited)')
                return
            }
            const cron = buildCronFromForm(frequency, time, dayOfWeek, customCron)
            const scheduleData = {
                name: name.trim(),
                cron,
                job_type: jobType,
                archival_policy: jobType === 'archive' ? 'delete_source' : 'none',
                confirm_archive_delete: jobType === 'archive' ? confirmArchiveDelete : false,
                backup_mode: isEdit ? (schedule?.backup_mode || 'full') : 'full',
                source_id: selectedSourceId,
                compression,
                bandwidth_limit_mibps: parsedBw || null,
                ...(isEdit ? {} : { enabled: true }),
            }

            if (isDemoMode) {
                onSuccess()
                handleClose()
            } else if (isEdit) {
                if (schedule) {
                    const res = await api.updateSchedule(schedule.id, scheduleData)
                    if (res.success) {
                        onSuccess()
                        onClose()
                    } else {
                        setError(res.error || 'Failed to update schedule')
                    }
                }
            } else {
                const res = await api.createSchedule(scheduleData)
                if (res.success) {
                    onSuccess()
                    handleClose()
                } else {
                    setError(res.error || 'Failed to create schedule')
                }
            }
        } catch {
            setError('Network error')
        } finally {
            setIsSubmitting(false)
        }
    }

    const cronPreview = buildCronFromForm(frequency, time, dayOfWeek, customCron)

    return (
        <Modal
            isOpen={isOpen}
            onClose={handleClose}
            titleId={`${prefix}-title`}
            panelClassName="w-full max-w-lg bg-[#121214] border border-[#27272a] rounded-lg shadow-2xl overflow-hidden max-h-[90vh] flex flex-col"
        >
            <div className="flex items-center justify-between px-6 py-4 border-b border-[#27272a]">
                <h2 id={`${prefix}-title`} className="text-sm font-bold text-white uppercase tracking-wider flex items-center gap-2">
                    <AppIcon name={isEdit ? "edit_calendar" : "calendar_add_on"} className="text-primary text-lg" />
                    {isEdit ? 'Edit Schedule' : 'Create Schedule'}
                </h2>
                <button
                    type="button"
                    onClick={handleClose}
                    aria-label={isEdit ? 'Close edit schedule modal' : 'Close create schedule modal'}
                    className="text-[#a1a1aa] hover:text-white"
                >
                    <AppIcon name="close" className="text-lg" />
                </button>
            </div>

            <div className="p-6 space-y-4 overflow-y-auto custom-scrollbar">
                {error && (
                    <div role="alert" className="p-3 bg-destructive/15 border border-destructive/30 rounded text-destructive-text text-xs">
                        {error}
                    </div>
                )}

                <div className="space-y-1.5">
                    <label htmlFor={`${prefix}-name`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                        Schedule Name
                    </label>
                    <input
                        id={`${prefix}-name`}
                        type="text"
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        placeholder="Daily Backup"
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                    />
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <div className="space-y-1.5">
                        <label htmlFor={`${prefix}-type`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                            Job Type
                        </label>
                        <select
                            id={`${prefix}-type`}
                            value={jobType}
                            onChange={(e) => {
                                const val = e.target.value as 'backup' | 'archive'
                                setJobType(val)
                                if (isEdit) {
                                    setConfirmArchiveDelete(val !== 'archive')
                                } else if (val !== 'archive') {
                                    setConfirmArchiveDelete(false)
                                }
                            }}
                            className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                        >
                            <option value="backup">Backup (Keep Source)</option>
                            <option value="archive">Archive (Verified — Source Currently Retained)</option>
                        </select>
                    </div>
                    <div className="space-y-1.5">
                        <label htmlFor={`${prefix}-source`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                            Source
                        </label>
                        <select
                            id={`${prefix}-source`}
                            value={selectedSourceId}
                            onChange={(e) => {
                                const nextId = e.target.value
                                setSelectedSourceId(nextId)
                                if (isEdit && jobType === 'archive' && String(nextId) !== String(schedule?.source_id || '')) {
                                    setConfirmArchiveDelete(false)
                                }
                            }}
                            className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                        >
                            <option value="" disabled>Select a source</option>
                            {sources.map(s => {
                                const supported = isScheduleSupportedSource(s)
                                const srcType = getSourceType(s).toUpperCase()
                                return (
                                    <option key={s.id} value={s.id} disabled={!supported}>
                                        {s.name} ({srcType}){supported ? '' : ' — Not supported for schedules'}
                                    </option>
                                )
                            })}
                        </select>
                    </div>
                </div>

                {jobType === 'archive' && (
                    <div className="p-3 rounded bg-amber-500/10 border border-amber-500/30 space-y-2">
                        <div className="text-xs font-bold text-amber-300 uppercase tracking-wider">
                            Archive Policy & Fail-Closed Retention
                        </div>
                        <p className="text-[11px] text-amber-200/90 leading-relaxed">
                            {isEdit
                                ? 'Scheduled Archive jobs write data to tape with checksum verification, currently retain source files with explicit job and audit warnings because atomic replacement protection cannot be guaranteed, and require renewed policy confirmation if the target source changes.'
                                : 'Scheduled Archive jobs write data to tape with checksum verification, currently retain source files with explicit job and audit warnings because atomic replacement protection cannot be guaranteed, and record this policy acknowledgment for manual cleanup.'}
                        </p>
                        <label className="flex items-start gap-2 cursor-pointer text-xs text-white">
                            <input
                                type="checkbox"
                                checked={confirmArchiveDelete}
                                onChange={(e) => setConfirmArchiveDelete(e.target.checked)}
                                className="mt-0.5"
                            />
                            <span>I confirm the Archive policy for this schedule (source files are currently retained with warnings until manual cleanup).</span>
                        </label>
                    </div>
                )}

                <div className="space-y-1.5">
                    <label htmlFor={`${prefix}-comp`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                        Compression
                    </label>
                    <select
                        id={`${prefix}-comp`}
                        value={compression}
                        onChange={(e) => setCompression(e.target.value)}
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                    >
                        <option value="zstd">Zstandard (High Performance)</option>
                        <option value="gzip">Gzip (Standard)</option>
                        <option value="lz4">LZ4 (Fastest)</option>
                        <option value="none">None (Disabled)</option>
                    </select>
                </div>

                <div className="space-y-1.5">
                    <label htmlFor={`${prefix}-bw`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                        Bandwidth Limit (MiB/s, blank = unlimited)
                    </label>
                    <input
                        id={`${prefix}-bw`}
                        type="number"
                        min={1}
                        max={10000}
                        step="any"
                        value={bandwidthLimit}
                        onChange={(e) => setBandwidthLimit(e.target.value)}
                        placeholder="Unlimited"
                        className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm font-mono text-white focus:border-primary/50 outline-none"
                    />
                </div>

                <div className="border-t border-[#27272a] pt-4 mt-2">
                    <div className="flex items-center justify-between mb-3">
                        <span className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">Frequency (UTC Cron)</span>
                        <span className="text-[10px] font-mono text-[#a1a1aa]">Local TZ: {getDisplayTimeZone()}</span>
                    </div>
                    <div className="flex gap-2 mb-4">
                        {(['daily', 'weekly', 'custom'] as ScheduleFrequency[]).map(f => (
                            <button
                                type="button"
                                key={f}
                                onClick={() => setFrequency(f)}
                                className={cn(
                                    "flex-1 py-2 text-xs font-bold uppercase tracking-wider rounded border transition-all",
                                    frequency === f
                                        ? "bg-primary/10 border-primary text-primary"
                                        : "bg-[#18181b] border-[#27272a] text-[#a1a1aa] hover:bg-[#27272a]"
                                )}
                            >
                                {f}
                            </button>
                        ))}
                    </div>

                    {frequency === 'daily' && (
                        <div className="space-y-1.5">
                            <label htmlFor={`${prefix}-daily-time`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                                Run At Time (UTC)
                            </label>
                            <input
                                id={`${prefix}-daily-time`}
                                type="time"
                                value={time}
                                onChange={(e) => setTime(e.target.value)}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                            />
                        </div>
                    )}

                    {frequency === 'weekly' && (
                        <div className="space-y-4">
                            <div className="space-y-1.5">
                                <label htmlFor={`${prefix}-dow`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                                    Day of Week (UTC)
                                </label>
                                <select
                                    id={`${prefix}-dow`}
                                    value={dayOfWeek}
                                    onChange={(e) => setDayOfWeek(e.target.value)}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                                >
                                    <option value="mon">Monday</option>
                                    <option value="tue">Tuesday</option>
                                    <option value="wed">Wednesday</option>
                                    <option value="thu">Thursday</option>
                                    <option value="fri">Friday</option>
                                    <option value="sat">Saturday</option>
                                    <option value="sun">Sunday</option>
                                </select>
                            </div>
                            <div className="space-y-1.5">
                                <label htmlFor={`${prefix}-weekly-time`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                                    Run At Time (UTC)
                                </label>
                                <input
                                    id={`${prefix}-weekly-time`}
                                    type="time"
                                    value={time}
                                    onChange={(e) => setTime(e.target.value)}
                                    className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm text-white focus:border-primary/50 outline-none"
                                />
                            </div>
                        </div>
                    )}

                    {frequency === 'custom' && (
                        <div className="space-y-1.5">
                            <label htmlFor={`${prefix}-cron`} className="block text-[10px] font-bold text-[#a1a1aa] uppercase tracking-widest">
                                Cron Expression (5 or 6 fields, UTC)
                            </label>
                            <input
                                id={`${prefix}-cron`}
                                type="text"
                                value={customCron}
                                onChange={(e) => setCustomCron(e.target.value)}
                                placeholder={isEdit ? "* * * * *" : "0 2 * * *"}
                                className="w-full bg-black/40 border border-[#27272a] rounded px-3 py-2 text-sm font-mono text-white focus:border-primary/50 outline-none"
                            />
                            <p className="text-[11px] text-[#a1a1aa]">Format: min hour dom mon dow (or sec min hour dom mon dow)</p>
                        </div>
                    )}
                    <div className="mt-2 text-[10px] font-mono text-[#a1a1aa]">
                        Cron preview (UTC): <span className="text-white">{cronPreview}</span>
                    </div>
                </div>
            </div>

            <div className="px-6 py-4 border-t border-[#27272a] bg-[#09090b] flex justify-end gap-2">
                <button
                    type="button"
                    onClick={handleClose}
                    className="px-4 py-2 text-[#a1a1aa] hover:text-white text-xs font-bold uppercase tracking-wider transition-colors"
                >
                    Cancel
                </button>
                <button
                    type="button"
                    onClick={() => void handleSubmit()}
                    disabled={isSubmitting || (jobType === 'archive' && !confirmArchiveDelete)}
                    className={cn(
                        "px-6 py-2 bg-primary hover:bg-green-400 text-black text-xs font-bold uppercase tracking-wider rounded transition-all",
                        (isSubmitting || (jobType === 'archive' && !confirmArchiveDelete)) && "opacity-50 cursor-not-allowed"
                    )}
                >
                    {isEdit
                        ? (isSubmitting ? 'Saving...' : 'Save Changes')
                        : (isSubmitting ? 'Creating...' : 'Create Schedule')}
                </button>
            </div>
        </Modal>
    )
}
