import { useEffect, useState } from 'react'
import { ShieldAlert, Pause, Play, RotateCcw } from 'lucide-react'
import { api } from '../../lib/api'

interface MoveEntry {
    id: number
    job_id: number
    rel_path: string
    state: string
    grace_remaining_seconds?: number | null
    conflict_reason?: string | null
}

export function VerifiedMovePanel() {
    const [entries, setEntries] = useState<MoveEntry[]>([])
    const [paused, setPaused] = useState(false)
    const [enabled, setEnabled] = useState(false)
    const [busy, setBusy] = useState(false)
    const [msg, setMsg] = useState<string | null>(null)
    const [error, setError] = useState<string | null>(null)

    const load = async () => {
        try {
            const res = await api.listMoveQuarantine()
            if (res.success && res.data) {
                setEntries((res.data.entries || []) as unknown as MoveEntry[])
                setPaused(Boolean(res.data.purge_paused))
                setEnabled(Boolean(res.data.allow_verified_move))
                setError(null)
            } else {
                setError(res.error || 'Failed to load Verified Move quarantine queue')
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Failed to load quarantine queue')
        }
    }

    useEffect(() => {
        let active = true
        api.listMoveQuarantine().then((res) => {
            if (!active) return
            if (!res.success || !res.data) {
                setError(res.error || 'Failed to load Verified Move quarantine queue')
                return
            }
            setEntries((res.data.entries || []) as unknown as MoveEntry[])
            setPaused(Boolean(res.data.purge_paused))
            setEnabled(Boolean(res.data.allow_verified_move))
        }).catch((err) => {
            if (active) setError(err instanceof Error ? err.message : 'Failed to load quarantine queue')
        })
        return () => {
            active = false
        }
    }, [])

    const togglePause = async () => {
        if (busy) return
        setBusy(true)
        setError(null)
        try {
            const res = paused ? await api.resumeMovePurge() : await api.pauseMovePurge()
            if (res.success) {
                setMsg(paused ? 'Verified Move purging resumed.' : 'Verified Move purging paused.')
                await load()
            } else {
                setError(res.error || 'Failed to toggle purge state')
            }
        } finally {
            setBusy(false)
        }
    }

    const rollback = async (id: number) => {
        if (busy) return
        setBusy(true)
        setError(null)
        try {
            const res = await api.rollbackMoveEntry(id)
            if (res.success) {
                setMsg(`Rolled back entry #${id}.`)
            } else {
                setError(res.error || 'Rollback failed')
            }
            await load()
        } finally {
            setBusy(false)
        }
    }

    return (
        <div className="space-y-3 rounded-lg border border-zinc-800 bg-zinc-900/60 p-4">
            <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                    <ShieldAlert className="h-4 w-4 text-amber-400" />
                    <h3 className="text-sm font-semibold text-zinc-100">Verified Move Quarantine Queue</h3>
                    <span className={`rounded px-2 py-0.5 text-[11px] font-medium ${enabled ? 'bg-amber-900/60 text-amber-200' : 'bg-zinc-800 text-zinc-400'}`}>
                        {enabled ? 'Opt-In Enabled' : 'Disabled (Safe Default)'}
                    </span>
                </div>
                <button type="button" disabled={busy} onClick={togglePause} className="flex items-center gap-1.5 rounded border border-zinc-700 px-3 py-1 text-xs text-zinc-200 hover:bg-zinc-800 disabled:opacity-50">
                    {paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
                    {paused ? 'Resume Purging' : 'Pause Purging'}
                </button>
            </div>
            <p className="text-xs text-zinc-400">
                Automatic source deletion stays disabled by default and is strictly refused on SMB, CIFS, NFS, SSH, rsync, S3, and B2 sources.
            </p>
            {msg && <div className="rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-200">{msg}</div>}
            {error && <div className="rounded border border-red-800 bg-red-950/40 px-3 py-1.5 text-xs text-red-300">{error}</div>}
            <div className="overflow-x-auto rounded border border-zinc-800">
                <table className="w-full text-left text-xs">
                    <thead className="bg-zinc-800/70 text-zinc-300">
                        <tr>
                            <th className="px-3 py-2">ID</th>
                            <th className="px-3 py-2">Job</th>
                            <th className="px-3 py-2">Path</th>
                            <th className="px-3 py-2">State</th>
                            <th className="px-3 py-2">Grace</th>
                            <th className="px-3 py-2">Action</th>
                        </tr>
                    </thead>
                    <tbody>
                        {entries.length === 0 ? (
                            <tr><td colSpan={6} className="px-3 py-3 text-center text-zinc-500">No files currently in quarantine.</td></tr>
                        ) : (
                            entries.map((e) => (
                                <tr key={e.id} className="border-t border-zinc-800">
                                    <td className="px-3 py-1.5 font-mono">{e.id}</td>
                                    <td className="px-3 py-1.5">#{e.job_id}</td>
                                    <td className="px-3 py-1.5 font-mono">{e.rel_path}</td>
                                    <td className="px-3 py-1.5">{e.state}</td>
                                    <td className="px-3 py-1.5">{e.grace_remaining_seconds != null ? `${Math.ceil(e.grace_remaining_seconds / 3600)}h` : '—'}</td>
                                    <td className="px-3 py-1.5">
                                        {e.state === 'QUARANTINED_GRACE_WAIT' && (
                                            <button type="button" disabled={busy} onClick={() => rollback(e.id)} className="flex items-center gap-1 rounded bg-zinc-800 px-2 py-1 hover:bg-zinc-700 disabled:opacity-50">
                                                <RotateCcw className="h-3 w-3" /> Rollback
                                            </button>
                                        )}
                                    </td>
                                </tr>
                            ))
                        )}
                    </tbody>
                </table>
            </div>
        </div>
    )
}
