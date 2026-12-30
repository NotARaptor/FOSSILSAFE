import { useCallback, useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { useAuth } from '@/contexts/authStore'
import { useToast } from '@/contexts/toastStore'
import { AppIcon } from '@/components/ui/AppIcon'
import ConfirmationModal from '@/components/ui/ConfirmationModal'

interface ExternalDriveItem {
    device: string
    name: string
    size: number
    size_human: string
    filesystem: string
    mount_point?: string | null
    uuid?: string | null
    is_mounted: boolean
    platform?: string
}

function useSafeRole(): string {
    try {
        return useAuth()?.user?.role ?? 'viewer'
    } catch {
        return 'viewer'
    }
}

export default function ExternalMediaPanel() {
    const role = useSafeRole()
    const canOperate = role === 'admin' || role === 'operator'
    const { showToast } = useToast()

    const [drives, setDrives] = useState<ExternalDriveItem[]>([])
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState<string | null>(null)
    const [selectedInfo, setSelectedInfo] = useState<ExternalDriveItem | null>(null)
    const [busyDevice, setBusyDevice] = useState<string | null>(null)
    const [confirmState, setConfirmState] = useState<{
        isOpen: boolean
        action: 'mount' | 'unmount'
        drive: ExternalDriveItem | null
    }>({ isOpen: false, action: 'mount', drive: null })

    const loadDrives = useCallback(async () => {
        setLoading(true)
        setError(null)
        try {
            const res = await api.listExternalMedia()
            if (res.success && res.data) {
                setDrives(res.data.drives || [])
            } else {
                setError(res.error || 'Failed to enumerate external media')
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Failed to enumerate external media')
        } finally {
            setLoading(false)
        }
    }, [])

    useEffect(() => {
        void loadDrives()
    }, [loadDrives])

    const handleInspect = async (device: string) => {
        const res = await api.getExternalMediaInfo(device)
        if (res.success && res.data?.drive) {
            setSelectedInfo(res.data.drive)
        } else {
            showToast(res.error || 'Failed to inspect device', 'error')
        }
    }

    const executeConfirmedAction = async () => {
        const target = confirmState.drive
        if (!target || !canOperate) return
        setBusyDevice(target.device)
        try {
            if (confirmState.action === 'mount') {
                const res = await api.mountExternalMedia(target.device)
                if (res.success) {
                    showToast(`Mounted ${target.device} at ${res.data?.mount_point || ''}`, 'success')
                } else {
                    showToast(res.error || `Failed to mount ${target.device}`, 'error')
                }
            } else {
                const res = await api.unmountExternalMedia(target.device)
                if (res.success) {
                    showToast(`Unmounted ${target.device}`, 'success')
                } else {
                    showToast(res.error || `Failed to unmount ${target.device}`, 'error')
                }
            }
            await loadDrives()
        } finally {
            setBusyDevice(null)
        }
    }

    return (
        <section className="space-y-4 bg-[#121214] border border-[#27272a] rounded-lg p-5" data-testid="external-media-panel">
            <div className="flex items-center justify-between gap-4">
                <div>
                    <h2 className="text-xs font-bold uppercase tracking-widest text-white flex items-center gap-2">
                        <AppIcon name="usb" className="text-primary text-base" />
                        External USB &amp; Block Media
                    </h2>
                    <p className="text-[11px] text-[#a1a1aa] mt-0.5">
                        Detect, inspect, and safely mount or unmount removable storage devices.
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => void loadDrives()}
                    disabled={loading}
                    className="px-3 py-1.5 rounded bg-[#18181b] border border-[#27272a] hover:border-primary/40 text-[10px] font-bold uppercase tracking-wider text-[#a1a1aa] hover:text-white disabled:opacity-50"
                >
                    {loading ? 'Scanning...' : 'Refresh'}
                </button>
            </div>

            {error && (
                <div role="alert" className="p-3 rounded bg-red-500/10 border border-red-500/30 text-red-200 text-xs">
                    {error}
                </div>
            )}

            {drives.length === 0 && !loading ? (
                <div className="p-4 rounded bg-black/20 border border-[#27272a] text-xs text-[#a1a1aa]">
                    No removable drives detected.
                </div>
            ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    {drives.map((drive) => (
                        <div key={drive.device} className="p-4 rounded bg-black/30 border border-[#27272a] space-y-2">
                            <div className="flex items-center justify-between gap-2">
                                <div>
                                    <div className="text-xs font-bold text-white">{drive.name || drive.device}</div>
                                    <div className="text-[11px] font-mono text-[#a1a1aa]">
                                        {drive.device} · {drive.size_human} · {drive.filesystem}
                                    </div>
                                </div>
                                <span className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase ${
                                    drive.is_mounted
                                        ? 'bg-green-500/15 text-green-300 border border-green-500/30'
                                        : 'bg-zinc-700/30 text-[#a1a1aa] border border-[#27272a]'
                                }`}>
                                    {drive.is_mounted ? 'Mounted' : 'Unmounted'}
                                </span>
                            </div>
                            {drive.mount_point && (
                                <div className="text-[11px] font-mono text-[#a1a1aa]">Mount: {drive.mount_point}</div>
                            )}
                            <div className="flex items-center gap-2 pt-1">
                                <button
                                    type="button"
                                    onClick={() => void handleInspect(drive.device)}
                                    className="px-2.5 py-1 rounded bg-[#18181b] border border-[#27272a] text-[10px] font-bold uppercase tracking-wider text-[#a1a1aa] hover:text-white"
                                >
                                    Info
                                </button>
                                {canOperate && (
                                    drive.is_mounted ? (
                                        <button
                                            type="button"
                                            disabled={busyDevice === drive.device}
                                            onClick={() => setConfirmState({ isOpen: true, action: 'unmount', drive })}
                                            className="px-2.5 py-1 rounded bg-amber-500/15 border border-amber-500/40 text-amber-200 text-[10px] font-bold uppercase tracking-wider disabled:opacity-50"
                                        >
                                            Unmount
                                        </button>
                                    ) : (
                                        <button
                                            type="button"
                                            disabled={busyDevice === drive.device}
                                            onClick={() => setConfirmState({ isOpen: true, action: 'mount', drive })}
                                            className="px-2.5 py-1 rounded bg-primary/15 border border-primary/40 text-primary text-[10px] font-bold uppercase tracking-wider disabled:opacity-50"
                                        >
                                            Mount
                                        </button>
                                    )
                                )}
                            </div>
                        </div>
                    ))}
                </div>
            )}

            {selectedInfo && (
                <div className="p-3 rounded bg-black/40 border border-[#27272a] text-[11px] font-mono text-[#a1a1aa] flex flex-wrap items-center justify-between gap-2">
                    <span>
                        {selectedInfo.device} | UUID: {selectedInfo.uuid || 'N/A'} | FS: {selectedInfo.filesystem} | Size: {selectedInfo.size_human}
                    </span>
                    <button
                        type="button"
                        onClick={() => setSelectedInfo(null)}
                        className="text-white hover:underline text-[10px] uppercase"
                    >
                        Dismiss
                    </button>
                </div>
            )}

            <ConfirmationModal
                isOpen={confirmState.isOpen}
                onClose={() => setConfirmState({ isOpen: false, action: 'mount', drive: null })}
                onConfirm={() => void executeConfirmedAction()}
                title={confirmState.action === 'mount' ? 'Mount External Media' : 'Unmount External Media'}
                message={confirmState.action === 'mount'
                    ? `Mount removable device ${confirmState.drive?.device || ''} (${confirmState.drive?.filesystem || 'unknown'})?`
                    : `Unmount removable device ${confirmState.drive?.device || ''} from ${confirmState.drive?.mount_point || 'its mount point'}? Ensure no active writes are in progress.`}
                variant={confirmState.action === 'mount' ? 'info' : 'warning'}
                confirmText={confirmState.action === 'mount' ? 'Mount Device' : 'Unmount Device'}
            />
        </section>
    )
}
