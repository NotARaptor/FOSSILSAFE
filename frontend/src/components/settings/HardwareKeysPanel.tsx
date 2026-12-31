import { useEffect, useState } from 'react'
import { KeyRound, RefreshCw, Unlock, ShieldOff } from 'lucide-react'
import { api } from '../../lib/api'

interface HardwareKeyMeta {
    key_id: string
    label: string
    provider: string
    fingerprint: string
    status: string
    rotated_from?: string | null
    created_at: string
}

export function HardwareKeysPanel() {
    const [keys, setKeys] = useState<HardwareKeyMeta[]>([])
    const [label, setLabel] = useState('')
    const [drive, setDrive] = useState(0)
    const [busy, setBusy] = useState(false)
    const [status, setStatus] = useState<string | null>(null)
    const [error, setError] = useState<string | null>(null)

    const refresh = async () => {
        try {
            const res = await api.listHardwareKeys()
            if (res.success && res.data) {
                setKeys(res.data.keys || [])
            } else {
                setError(res.error || 'Failed to load hardware keys')
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Failed to load hardware keys')
        }
    }

    useEffect(() => {
        let active = true
        api.listHardwareKeys().then((res) => {
            if (!active) return
            if (!res.success || !res.data) {
                setError(res.error || 'Failed to load hardware keys')
                return
            }
            setKeys(res.data.keys || [])
        }).catch((err) => {
            if (active) setError(err instanceof Error ? err.message : 'Failed to load hardware keys')
        })
        return () => {
            active = false
        }
    }, [])

    const handleGenerate = async () => {
        if (busy) return
        setBusy(true)
        setError(null)
        setStatus(null)
        try {
            const res = await api.generateHardwareKey(label.trim() || 'LTO Hardware Key')
            if (res.success) {
                setLabel('')
                setStatus('Generated new 256-bit LTO hardware encryption key.')
                await refresh()
            } else {
                setError(res.error || 'Failed to generate hardware key')
            }
        } finally {
            setBusy(false)
        }
    }

    const handleRotate = async (keyId: string) => {
        if (busy) return
        setBusy(true)
        setError(null)
        setStatus(null)
        try {
            const res = await api.rotateHardwareKey(keyId)
            if (res.success) {
                setStatus(`Rotated key ${keyId}. Previous key retained for recovery.`)
                await refresh()
            } else {
                setError(res.error || 'Rotation failed')
            }
        } finally {
            setBusy(false)
        }
    }

    const handleUnlock = async (keyId: string) => {
        if (busy) return
        setBusy(true)
        setError(null)
        setStatus(null)
        try {
            const res = await api.unlockDriveHardwareKey(keyId, drive)
            if (res.success) {
                setStatus(`Loaded key ${keyId} onto drive ${drive}.`)
            } else {
                setError(res.error || 'Unlock failed')
            }
        } finally {
            setBusy(false)
        }
    }

    const handleClearDrive = async () => {
        if (busy) return
        setBusy(true)
        setError(null)
        setStatus(null)
        try {
            const res = await api.clearDriveHardwareKey(drive)
            if (res.success) {
                setStatus(`Cleared hardware encryption state on drive ${drive}.`)
            } else {
                setError(res.error || 'Failed to clear drive encryption key')
            }
        } finally {
            setBusy(false)
        }
    }

    return (
        <div className="space-y-4 rounded-lg border border-zinc-800 bg-zinc-900/60 p-4">
            <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                    <KeyRound className="h-4 w-4 text-emerald-400" />
                    <h3 className="text-sm font-semibold text-zinc-100">LTO Hardware Encryption Keys (stenc / LTO-AES)</h3>
                </div>
                <div className="flex items-center gap-2">
                    <label className="text-xs text-zinc-400">Drive</label>
                    <input type="number" min={0} value={drive} onChange={(e) => setDrive(Number(e.target.value))} className="w-16 rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-xs" />
                    <button type="button" disabled={busy} onClick={handleClearDrive} className="flex items-center gap-1 rounded border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 hover:bg-zinc-800 disabled:opacity-50">
                        <ShieldOff className="h-3.5 w-3.5" />
                        Clear Drive Key
                    </button>
                </div>
            </div>

            <div className="flex gap-2">
                <input
                    value={label}
                    onChange={(e) => setLabel(e.target.value)}
                    placeholder="Key label (e.g. Offsite Vault 2027)"
                    className="flex-1 rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100"
                />
                <button type="button" disabled={busy} onClick={handleGenerate} className="rounded bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50">
                    {busy ? 'Working…' : 'Generate 256-bit Key'}
                </button>
            </div>

            {status && <div className="rounded border border-emerald-800 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">{status}</div>}
            {error && <div className="rounded border border-red-800 bg-red-950/40 px-3 py-2 text-xs text-red-300">{error}</div>}

            <div className="overflow-x-auto rounded border border-zinc-800">
                <table className="w-full text-left text-xs">
                    <thead className="bg-zinc-800/70 text-zinc-300">
                        <tr>
                            <th className="px-3 py-2">Key ID</th>
                            <th className="px-3 py-2">Label</th>
                            <th className="px-3 py-2">Fingerprint</th>
                            <th className="px-3 py-2">Status</th>
                            <th className="px-3 py-2">Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        {keys.length === 0 ? (
                            <tr><td colSpan={5} className="px-3 py-3 text-center text-zinc-500">No hardware keys configured.</td></tr>
                        ) : (
                            keys.map((k) => (
                                <tr key={k.key_id} className="border-t border-zinc-800">
                                    <td className="px-3 py-2 font-mono">{k.key_id}</td>
                                    <td className="px-3 py-2">{k.label}</td>
                                    <td className="px-3 py-2 font-mono text-zinc-400">{k.fingerprint}</td>
                                    <td className="px-3 py-2">{k.status}</td>
                                    <td className="flex gap-2 px-3 py-2">
                                        <button type="button" disabled={busy} onClick={() => handleRotate(k.key_id)} className="flex items-center gap-1 rounded bg-zinc-800 px-2 py-1 hover:bg-zinc-700 disabled:opacity-50">
                                            <RefreshCw className="h-3 w-3" /> Rotate
                                        </button>
                                        <button type="button" disabled={busy} onClick={() => handleUnlock(k.key_id)} className="flex items-center gap-1 rounded bg-zinc-800 px-2 py-1 hover:bg-zinc-700 disabled:opacity-50">
                                            <Unlock className="h-3 w-3" /> Unlock Drive
                                        </button>
                                    </td>
                                </tr>
                            ))
                        )}
                    </tbody>
                </table>
            </div>
            <p className="text-xs text-zinc-500">Raw key material is never displayed, logged, or stored on tape catalogs. Only key_id references are written to signed v2 catalogs.</p>
        </div>
    )
}
