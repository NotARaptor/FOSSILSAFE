import { useState, useEffect } from "react"
import { api, Tape } from "@/lib/api"
import { useDemoMode } from "@/lib/demoMode"
import { isEligibleDataTape } from "@/lib/media"
import CatalogRebuildWizard from "@/components/recovery/CatalogRebuildWizard"
import EmergencyDumpModal from "@/components/recovery/EmergencyDumpModal"
import ExternalCatalogImportModal from "@/components/recovery/ExternalCatalogImportModal"
import RecoveryChecklist from "@/components/recovery/RecoveryChecklist"

export default function RecoveryPage() {
    const { isDemoMode } = useDemoMode()
    const [tapes, setTapes] = useState<Tape[]>([])
    const [loading, setLoading] = useState(!isDemoMode)
    const [error, setError] = useState<string | null>(null)
    const [showRebuildWizard, setShowRebuildWizard] = useState(false)
    const [showDumpModal, setShowDumpModal] = useState(false)
    const [showImportModal, setShowImportModal] = useState(false)

    const eligibleTapes = tapes.filter((t) => isEligibleDataTape(t, 'write'))

    const fetchTapes = async () => {
        if (isDemoMode) {
            setTapes([
                { barcode: 'LTO-8-0042', status: 'available', location_type: 'slot' },
                { barcode: 'LTO-8-0039', status: 'available', location_type: 'slot' },
                { barcode: 'LTO-8-0035', status: 'available', location_type: 'slot' },
            ])
            setLoading(false)
            return
        }
        setLoading(true)
        setError(null)
        try {
            const res = await api.getTapes()
            if (res.success && res.data) {
                setTapes(res.data.tapes || [])
            } else {
                setError(res.error || 'Failed to load tapes')
            }
        } catch {
            setError('Connection error. Please check backend status.')
        } finally {
            setLoading(false)
        }
    }

    useEffect(() => {
        void fetchTapes()
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isDemoMode])

    return (
        <div className="flex flex-col gap-8">
            <header className="flex items-center justify-between">
                <div>
                    <h1 className="text-xl font-bold tracking-tight text-white uppercase antialiased">Disaster Recovery</h1>
                    <div className="flex items-center gap-2 mt-1">
                        <span className="px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-destructive/15 text-destructive-text border border-destructive/30 uppercase tracking-widest">
                            Critical System Area
                        </span>
                    </div>
                </div>
            </header>

            {loading && (
                <div className="flex items-center justify-center py-12">
                    <div className="flex flex-col items-center gap-3">
                        <div className="size-8 rounded-full border-2 border-primary/20 border-t-primary animate-spin"></div>
                        <span className="text-[10px] font-bold uppercase tracking-widest text-[#a1a1aa]">Loading Recovery Options...</span>
                    </div>
                </div>
            )}

            {error && (
                <div className="p-4 rounded bg-destructive/10 border border-destructive/30 flex items-center gap-3">
                    <span className="material-symbols-outlined text-destructive-text">error</span>
                    <div className="flex-1">
                        <p className="text-sm text-destructive-text font-bold">{error}</p>
                        <p className="text-[11px] text-[#a1a1aa] mt-1">Recovery operations may be limited until inventory connection is restored.</p>
                    </div>
                    <button
                        type="button"
                        onClick={() => void fetchTapes()}
                        className="px-3 py-1.5 rounded bg-destructive/20 border border-destructive/30 text-destructive-text text-[10px] font-bold uppercase tracking-wider hover:bg-destructive/30 transition-all"
                    >
                        Retry
                    </button>
                </div>
            )}

            <RecoveryChecklist />

            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
                <button
                    type="button"
                    onClick={() => setShowRebuildWizard(true)}
                    className="bg-[#121214] border border-[#27272a] rounded-lg p-6 group hover:border-primary/50 transition-all text-left flex flex-col items-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                >
                    <div className="size-12 rounded-lg bg-primary/10 flex items-center justify-center mb-4 group-hover:bg-primary/20 transition-colors">
                        <span className="material-symbols-outlined text-2xl text-primary">medical_services</span>
                    </div>
                    <h3 className="text-sm font-bold text-white uppercase tracking-wider mb-2">Rebuild Catalog</h3>
                    <p className="text-xs text-[#a1a1aa] leading-relaxed">
                        Scan data cartridges to reconstruct the file catalog database if the primary catalog is lost or incomplete.
                    </p>
                </button>

                <button
                    type="button"
                    onClick={() => setShowImportModal(true)}
                    className="bg-[#121214] border border-[#27272a] rounded-lg p-6 group hover:border-primary/50 transition-all text-left flex flex-col items-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                >
                    <div className="size-12 rounded-lg bg-[#27272a] flex items-center justify-center mb-4 group-hover:bg-primary/10 group-hover:text-primary transition-colors">
                        <span className="material-symbols-outlined text-2xl text-[#a1a1aa] group-hover:text-primary transition-colors">input</span>
                    </div>
                    <h3 className="text-sm font-bold text-white uppercase tracking-wider mb-2">Import External Catalog</h3>
                    <p className="text-xs text-[#a1a1aa] leading-relaxed">
                        Import catalog metadata and DR artifacts from a foreign recovery tape or exported JSON catalog file.
                    </p>
                </button>

                <button
                    type="button"
                    onClick={() => setShowDumpModal(true)}
                    className="bg-[#121214] border border-[#27272a] rounded-lg p-6 group hover:border-destructive/50 transition-all text-left flex flex-col items-start border-l-4 border-l-destructive focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-destructive"
                >
                    <div className="size-12 rounded-lg bg-destructive/10 flex items-center justify-center mb-4 group-hover:bg-destructive/20 transition-colors">
                        <span className="material-symbols-outlined text-2xl text-destructive-text">sos</span>
                    </div>
                    <h3 className="text-sm font-bold text-white uppercase tracking-wider mb-2">Emergency Dump</h3>
                    <p className="text-xs text-[#a1a1aa] leading-relaxed">
                        Bypass catalog indexes and extract tape contents directly to a destination folder. Use when catalog rebuild fails.
                    </p>
                </button>

                <div
                    aria-disabled="true"
                    className="bg-[#121214]/60 border border-[#27272a] rounded-lg p-6 text-left flex flex-col items-start border-l-4 border-l-[#3f3f46] opacity-75"
                >
                    <div className="w-full flex items-center justify-between gap-2 mb-4">
                        <div className="size-12 rounded-lg bg-[#27272a]/70 flex items-center justify-center">
                            <span className="material-symbols-outlined text-2xl text-[#a1a1aa]">settings_backup_restore</span>
                        </div>
                        <span className="px-2 py-0.5 rounded bg-[#27272a] text-[#e4e4e7] text-[9px] font-mono font-bold uppercase tracking-wider">
                            Unavailable
                        </span>
                    </div>
                    <h3 className="text-sm font-bold text-white uppercase tracking-wider mb-2">Full System Restore</h3>
                    <p className="text-xs text-[#a1a1aa] leading-relaxed">
                        Bare-metal appliance rollback is not supported in this release. Use <strong className="text-white">Import External Catalog</strong> (for DB/config DR restore) or <strong className="text-white">Rebuild Catalog</strong> followed by selective file restore.
                    </p>
                </div>
            </div>

            <CatalogRebuildWizard
                isOpen={showRebuildWizard}
                onClose={() => setShowRebuildWizard(false)}
                tapes={eligibleTapes.map(t => ({ barcode: t.barcode, alias: t.alias, status: t.status }))}
            />

            <EmergencyDumpModal
                isOpen={showDumpModal}
                onClose={() => setShowDumpModal(false)}
                tapes={eligibleTapes.map(t => ({ barcode: t.barcode, alias: t.alias, status: t.status }))}
            />

            <ExternalCatalogImportModal
                isOpen={showImportModal}
                onClose={() => setShowImportModal(false)}
                tapes={eligibleTapes.map(t => ({ barcode: t.barcode, alias: t.alias, status: t.status }))}
            />
        </div>
    )
}
