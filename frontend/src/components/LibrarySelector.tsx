import React, { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { Server } from 'lucide-react'

interface Library {
    id: string
    display_name: string
    is_default: boolean
}

const LibrarySelector: React.FC = () => {
    const [libraries, setLibraries] = useState<Library[]>([])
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

    const currentLib = libraries.find(l => l.is_default) || libraries[0]

    return (
        <div
            className="flex items-center gap-3 bg-[#121214] border border-[#27272a] px-4 py-2 rounded"
            title="Multi-library runtime switching is not active; displaying the configured default library."
        >
            <Server className="size-4 text-primary" />
            <div className="text-left">
                <div className="text-[8px] font-bold text-[#a1a1aa] uppercase tracking-widest leading-none mb-1">
                    Active Library ({libraries.length} Configured · Single-Context)
                </div>
                <div className="text-[10px] font-bold text-white uppercase tracking-wider">
                    {currentLib.display_name}
                </div>
            </div>
        </div>
    )
}

export default LibrarySelector
