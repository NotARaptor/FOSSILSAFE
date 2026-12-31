import { useState } from 'react'
import { Film, Search } from 'lucide-react'
import { api } from '../../lib/api'

interface MediaAsset {
    id: number
    rel_path: string
    tape_barcode?: string
    media_type?: string
    codec?: string
    width?: number
    height?: number
    duration_sec?: number
    has_thumbnail?: boolean
}

export function MediaSearchPanel() {
    const [q, setQ] = useState('')
    const [codec, setCodec] = useState('')
    const [mediaType, setMediaType] = useState('')
    const [assets, setAssets] = useState<MediaAsset[]>([])
    const [searched, setSearched] = useState(false)
    const [busy, setBusy] = useState(false)
    const [error, setError] = useState<string | null>(null)

    const handleSearch = async () => {
        if (busy) return
        setBusy(true)
        setError(null)
        try {
            const res = await api.searchMediaAssets({ q, codec, media_type: mediaType, limit: 50 })
            if (res.success && res.data) {
                setAssets((res.data.assets || []) as unknown as MediaAsset[])
                setSearched(true)
            } else {
                setError(res.error || 'Media search failed')
            }
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Media search failed')
        } finally {
            setBusy(false)
        }
    }

    return (
        <div className="space-y-3 rounded-lg border border-zinc-800 bg-zinc-900/60 p-4">
            <div className="flex items-center gap-2">
                <Film className="h-4 w-4 text-sky-400" />
                <h3 className="text-sm font-semibold text-zinc-100">Offline Media Preview Search</h3>
            </div>
            <div className="flex flex-wrap gap-2">
                <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filename, container, or timecode…" className="flex-1 rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100" />
                <input value={codec} onChange={(e) => setCodec(e.target.value)} placeholder="Codec (e.g. h264)" className="w-32 rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100" />
                <select value={mediaType} onChange={(e) => setMediaType(e.target.value)} className="rounded border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs text-zinc-100">
                    <option value="">All Types</option>
                    <option value="video">Video</option>
                    <option value="image">Image</option>
                    <option value="audio">Audio</option>
                </select>
                <button type="button" disabled={busy} onClick={handleSearch} className="flex items-center gap-1 rounded bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50">
                    <Search className="h-3.5 w-3.5" /> {busy ? 'Searching…' : 'Search'}
                </button>
            </div>
            {error && <div className="rounded border border-red-800 bg-red-950/40 px-3 py-1.5 text-xs text-red-300">{error}</div>}
            {searched && assets.length === 0 && (
                <p className="text-xs text-zinc-500">No indexed media assets matched your filters.</p>
            )}
            {assets.length > 0 && (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {assets.map((a) => (
                        <div key={a.id} className="overflow-hidden rounded border border-zinc-800 bg-zinc-950">
                            {a.has_thumbnail ? (
                                <img src={`/api/media/assets/${a.id}/thumbnail`} alt={a.rel_path} className="h-32 w-full object-cover" />
                            ) : (
                                <div className="flex h-32 items-center justify-center bg-zinc-900 text-xs text-zinc-500">No thumbnail</div>
                            )}
                            <div className="space-y-1 p-2.5 text-xs">
                                <div className="truncate font-mono text-zinc-200" title={a.rel_path}>{a.rel_path}</div>
                                <div className="flex flex-wrap gap-2 text-[11px] text-zinc-400">
                                    <span>{a.tape_barcode || '—'}</span>
                                    {a.codec && <span>{a.codec}</span>}
                                    {a.width && a.height && <span>{a.width}×{a.height}</span>}
                                    {a.duration_sec != null && <span>{a.duration_sec}s</span>}
                                </div>
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </div>
    )
}
