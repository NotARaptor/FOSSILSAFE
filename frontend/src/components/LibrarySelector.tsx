import React, { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { Server } from 'lucide-react'

interface Library {
    id: string
    display_name: string
    is_default: boolean
}

const STORAGE_KEY = 'fossilsafe_active_library_id'

interface LibrarySelectorProps {
    onChange?: (libraryId: string) => void
}

const LibrarySelector: React.FC<LibrarySelectorProps> = ({ onChange }) => {
    const [libraries, setLibraries] = useState<Library[]>([])
    const [selectedId, setSelectedId] = useState<string>('')
    const [loading, setLoading] = useState(true)

    useEffect(() => {
        const fetchLibraries = async () => {
            try {
                const res = await api.listLibraries()
                const rawData = res.data as unknown as Library[] | { data?: Library[]; libraries?: Library[] } | undefined
                const libs: Library[] = Array.isArray(rawData)
                    ? rawData
                    : (rawData?.data || rawData?.libraries || [])
                if (res.success && libs.length > 0) {
                    setLibraries(libs)
                    let saved = ''
                    try {
                        saved = window.sessionStorage?.getItem(STORAGE_KEY) || ''
                    } catch {
                        saved = ''
                    }
                    const fallback = libs.find((l) => l.is_default)?.id || libs[0].id
                    setSelectedId(libs.some((l) => l.id === saved) ? saved : fallback)
                }
            } catch (err) {
                console.error('Failed to fetch libraries', err)
            } finally {
                setLoading(false)
            }
        }
        fetchLibraries()
    }, [])

    if (loading || libraries.length <= 1) return null

    const handleSelect = (nextId: string) => {
        setSelectedId(nextId)
        try {
            window.sessionStorage?.setItem(STORAGE_KEY, nextId)
        } catch {
            // Ignore storage restrictions
        }
        window.dispatchEvent(new CustomEvent('fossilsafe:library-changed', { detail: { libraryId: nextId } }))
        onChange?.(nextId)
    }

    return (
        <div
            className="flex items-center gap-3 bg-[#121214] border border-[#27272a] px-3 py-1.5 rounded"
            data-testid="library-selector"
        >
            <Server className="size-4 text-primary shrink-0" />
            <div className="text-left">
                <label
                    htmlFor="active-library-select"
                    className="block text-[8px] font-bold text-[#a1a1aa] uppercase tracking-widest leading-none mb-1"
                >
                    Active Library ({libraries.length})
                </label>
                <select
                    id="active-library-select"
                    value={selectedId}
                    onChange={(e) => handleSelect(e.target.value)}
                    className="bg-transparent text-[10px] font-bold text-white uppercase tracking-wider outline-none cursor-pointer"
                >
                    {libraries.map((lib) => (
                        <option key={lib.id} value={lib.id} className="bg-[#121214] text-white">
                            {lib.display_name}
                        </option>
                    ))}
                </select>
            </div>
        </div>
    )
}

export default LibrarySelector
