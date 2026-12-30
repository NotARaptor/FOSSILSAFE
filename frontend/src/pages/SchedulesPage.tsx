import { useState, useEffect, useCallback } from "react"
import { api } from "@/lib/api"
import { useDemoMode } from "@/lib/demoModeData"
import { formatLocalTimestamp, getDisplayTimeZone } from "@/lib/format"
import CreateScheduleModal from "@/components/schedules/CreateScheduleModal"
import EditScheduleModal from "@/components/schedules/EditScheduleModal"
import { ErrorState } from "@/components/ui/ErrorState"
import ConfirmationModal from "@/components/ui/ConfirmationModal"
import { AppIcon } from "@/components/ui/AppIcon"
import { useToast } from "@/contexts/toastStore"

interface ScheduleEntry {
    id: string
    name: string
    cron: string
    job_type?: string
    enabled?: boolean
    last_run?: string
    next_run?: string
    source_id?: string | number
    compression?: string
}

export default function SchedulesPage() {
    const { isDemoMode } = useDemoMode()
    const { showToast } = useToast()
    const [schedules, setSchedules] = useState<ScheduleEntry[]>([])
    const [isLoading, setIsLoading] = useState(true)
    const [error, setError] = useState<string | null>(null)
    const [showCreateModal, setShowCreateModal] = useState(false)
    const [editSchedule, setEditSchedule] = useState<{ isOpen: boolean; data: ScheduleEntry | null }>({
        isOpen: false,
        data: null
    })

    const [confirmModal, setConfirmModal] = useState<{
        isOpen: boolean;
        id: string | null;
    }>({
        isOpen: false,
        id: null
    })

    const fetchSchedules = useCallback(async () => {
        setIsLoading(true)
        setError(null)
        if (isDemoMode) {
            setSchedules([
                { id: '1', name: 'Daily Backup', cron: '0 2 * * *', job_type: 'backup', enabled: true, last_run: '2023-10-24 02:00', next_run: '2023-10-25 02:00', source_id: 1, compression: 'zstd' },
                { id: '2', name: 'Weekly Archive', cron: '0 4 * * 0', job_type: 'archive', enabled: true, last_run: '2023-10-22 04:00', next_run: '2023-10-29 04:00', source_id: 2, compression: 'lz4' }
            ])
            setIsLoading(false)
            return
        }

        try {
            const res = await api.getSchedules()
            if (res.success && res.data) {
                setSchedules(res.data.schedules as ScheduleEntry[])
            } else {
                setError(res.error || 'Failed to fetch schedules')
            }
        } catch (err) {
            console.error(err)
            setError('Network error or backend unreachable')
        } finally {
            setIsLoading(false)
        }
    }, [isDemoMode])

    useEffect(() => {
        void fetchSchedules()
    }, [fetchSchedules])

    const handleDelete = async (id: string) => {
        if (isDemoMode) {
            setSchedules(prev => prev.filter(s => s.id !== id))
            return
        }

        const res = await api.deleteSchedule(id)
        if (res.success) {
            showToast('Schedule deleted', 'success')
            void fetchSchedules()
        } else {
            showToast(`Failed to delete schedule: ${res.error || 'Unknown error'}`, 'error')
        }
    }

    const handleToggle = async (schedule: ScheduleEntry) => {
        if (isDemoMode) {
            setSchedules(prev => prev.map(s => s.id === schedule.id ? { ...s, enabled: !s.enabled } : s))
            return
        }
        const res = await api.toggleSchedule(schedule.id)
        if (res.success) {
            showToast(`Schedule ${schedule.enabled ? 'paused' : 'enabled'}`, 'success')
            void fetchSchedules()
        } else {
            showToast(`Failed to toggle schedule: ${res.error || 'Unknown error'}`, 'error')
        }
    }


    return (
        <div className="flex flex-col gap-8 h-full">
            <header className="flex items-center justify-between shrink-0">
                <div>
                    <h1 className="text-xl font-bold tracking-tight text-white uppercase antialiased">Schedules</h1>
                    <p className="text-xs text-[#a1a1aa] font-mono mt-1">Automated job execution</p>
                </div>
                    <button
                        onClick={() => setShowCreateModal(true)}
                        className="px-4 py-2 text-xs font-bold uppercase tracking-wider rounded transition-all flex items-center gap-2 bg-primary hover:bg-green-400 text-black shadow-[0_4px_12px_rgba(25,230,100,0.2)]"
                    >
                        <AppIcon name="add" className="text-sm" />
                        Create Schedule
                    </button>
            </header>

            <div className="flex-1 min-h-0 bg-[#121214] border border-[#27272a] rounded-lg overflow-hidden flex flex-col">
                <div className="overflow-auto flex-1 custom-scrollbar">
                    <table className="w-full text-left text-xs">
                        <thead className="bg-[#18181b] text-[9px] font-bold uppercase tracking-widest text-[#a1a1aa] border-b border-[#27272a] sticky top-0 z-10">
                            <tr>
                                <th className="px-6 py-4">Name</th>
                                <th className="px-6 py-4">Schedule (Cron)</th>
                                <th className="px-6 py-4">Type</th>
                                <th className="px-6 py-4">Next Run ({getDisplayTimeZone()})</th>
                                <th className="px-6 py-4">Status</th>
                                <th className="px-6 py-4 text-right">Actions</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-[#27272a]">
                            {isLoading ? (
                                <tr><td colSpan={6} className="px-6 py-12 text-center text-[#a1a1aa]">Loading schedules...</td></tr>
                            ) : error ? (
                                <tr>
                                    <td colSpan={6} className="p-4">
                                        <ErrorState
                                            title="Failed to Load Schedules"
                                            message={error}
                                            retry={fetchSchedules}
                                            retryLabel="Retry"
                                            className="h-64 border-none bg-transparent"
                                        />
                                    </td>
                                </tr>
                            ) : schedules.length === 0 ? (
                                <tr><td colSpan={6} className="px-6 py-12 text-center text-[#a1a1aa]">No schedules configured</td></tr>
                            ) : schedules.map((schedule) => (
                                <tr key={schedule.id} className="hover:bg-white/[0.02] transition-colors group">
                                    <td className="px-6 py-4 font-bold text-white">{schedule.name}</td>
                                    <td className="px-6 py-4 font-mono text-[#a1a1aa]">{schedule.cron}</td>
                                    <td className="px-6 py-4">
                                        <span className="px-2 py-1 rounded bg-[#27272a] border border-[#3f3f46] text-[10px] uppercase font-bold text-[#a1a1aa]">{schedule.job_type}</span>
                                    </td>
                                    <td className="px-6 py-4 font-mono text-primary">
                                        {schedule.next_run ? formatLocalTimestamp(schedule.next_run) : (schedule.enabled ? 'Pending' : 'Paused')}
                                    </td>
                                    <td className="px-6 py-4">
                                        <button
                                            type="button"
                                            onClick={() => void handleToggle(schedule)}
                                            aria-label={`${schedule.enabled ? 'Pause' : 'Enable'} schedule ${schedule.name}`}
                                            className={`px-2 py-1 rounded text-[9px] font-bold uppercase tracking-widest transition-colors ${schedule.enabled ? 'bg-primary/10 text-primary border border-primary/20 hover:bg-primary/20' : 'bg-[#27272a] text-[#a1a1aa] hover:text-white'}`}
                                        >
                                            {schedule.enabled ? 'Active' : 'Disabled'}
                                        </button>
                                    </td>
                                    <td className="px-6 py-4 text-right">
                                        <div className="flex justify-end gap-2">
                                            <button
                                                type="button"
                                                onClick={() => setEditSchedule({ isOpen: true, data: schedule })}
                                                aria-label={`Edit schedule ${schedule.name}`}
                                                className="p-1.5 rounded text-[#a1a1aa] hover:text-primary hover:bg-white/5 transition-colors"
                                                title="Edit Schedule"
                                            >
                                                <AppIcon name="edit" className="text-lg" />
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => setConfirmModal({ isOpen: true, id: schedule.id })}
                                                aria-label={`Delete schedule ${schedule.name}`}
                                                className="p-1.5 rounded text-[#a1a1aa] hover:text-destructive-text hover:bg-destructive/10 transition-colors"
                                                title="Delete Schedule"
                                            >
                                                <AppIcon name="delete" className="text-lg" />
                                            </button>
                                        </div>
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            </div>

            <CreateScheduleModal
                isOpen={showCreateModal}
                onClose={() => setShowCreateModal(false)}
                onSuccess={fetchSchedules}
            />

            <EditScheduleModal
                isOpen={editSchedule.isOpen}
                onClose={() => setEditSchedule({ isOpen: false, data: null })}
                onSuccess={fetchSchedules}
                schedule={editSchedule.data}
            />

            <ConfirmationModal
                isOpen={confirmModal.isOpen}
                onClose={() => setConfirmModal({ isOpen: false, id: null })}
                onConfirm={() => confirmModal.id && handleDelete(confirmModal.id)}
                title="Delete Schedule"
                message="Are you sure you want to delete this schedule? This action cannot be undone."
                variant="danger"
                confirmText="Delete Schedule"
            />
        </div>
    )
}


