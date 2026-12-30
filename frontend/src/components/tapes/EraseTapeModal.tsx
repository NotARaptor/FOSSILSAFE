import React, { useState, useEffect } from "react"
import { api } from "@/lib/api"
import { getErrorMessage } from "@/lib/errors"
import { useToast } from "@/contexts/toastStore"
import { AppIcon } from "@/components/ui/AppIcon"
import { Modal } from "@/components/ui/Modal"

export type EraseMode = 'quick' | 'format' | 'secure'

const ERASE_MODES: Array<{
    value: EraseMode
    label: string
    time: string
    desc: string
    icon: string
}> = [
    {
        value: 'quick',
        label: 'Quick Erase',
        time: '~5 seconds',
        desc: 'Writes EOD marker at start of tape. Existing blocks remain until overwritten.',
        icon: 'bolt',
    },
    {
        value: 'format',
        label: 'Reformat (LTFS)',
        time: '~30 seconds',
        desc: 'Reinitializes LTFS filesystem. Tape is ready for immediate use.',
        icon: 'format_paint',
    },
    {
        value: 'secure',
        label: 'Secure Erase',
        time: '4-10 hours',
        desc: 'Full physical overwrite across the entire cartridge.',
        icon: 'shield_lock',
    },
]

interface EraseTapeModalProps {
    isOpen: boolean
    onClose: () => void
    barcode?: string
    barcodes?: string[]
    isBulk?: boolean
    drive?: number
    wormLocked?: boolean
    onSuccess?: (mode: EraseMode) => void
    className?: string
}

export default function EraseTapeModal({
    isOpen,
    onClose,
    barcode = '',
    barcodes = [],
    isBulk = false,
    drive = 0,
    wormLocked = false,
    onSuccess,
    className,
}: EraseTapeModalProps) {
    const { showToast } = useToast()
    const [mode, setMode] = useState<EraseMode>('quick')
    const [confirmText, setConfirmText] = useState('')
    const [submitting, setSubmitting] = useState(false)
    const [error, setError] = useState('')

    useEffect(() => {
        if (isOpen) {
            setMode('quick')
            setConfirmText('')
            setError('')
            setSubmitting(false)
        }
    }, [isOpen, barcode, isBulk])

    const expectedConfirmation = isBulk ? 'BULK_WIPE' : barcode
    const targetTitle = isBulk ? `Erase ${barcodes.length} Tapes` : `Erase ${barcode}`
    const isLocked = Boolean(wormLocked && !isBulk)

    const handleSubmit = async (e: React.FormEvent) => {
        e.preventDefault()
        if (submitting || isLocked) return
        if (confirmText !== expectedConfirmation) {
            setError(`Type "${expectedConfirmation}" exactly to confirm.`)
            return
        }

        setSubmitting(true)
        setError('')
        try {
            if (isBulk) {
                const res = await api.post('/api/library/bulk-wipe', {
                    barcodes,
                    confirmation: 'BULK_WIPE',
                    erase_mode: mode,
                })
                if (!res.success) {
                    const msg = res.error || 'Bulk erase failed'
                    setError(msg)
                    showToast(msg, 'error')
                    return
                }
                showToast('Bulk erase started.', 'success')
                onSuccess?.(mode)
                onClose()
            } else {
                const res = await api.wipeTape(barcode, drive, mode)
                if (!res.success) {
                    const msg = res.error || 'Erase failed'
                    setError(msg)
                    showToast(msg, 'error')
                    return
                }
                showToast(`Started ${mode} erase for ${barcode}`, 'success')
                onSuccess?.(mode)
                onClose()
            }
        } catch (err: unknown) {
            const msg = `Erase failed: ${getErrorMessage(err, 'Unknown error')}`
            setError(msg)
            showToast(msg, 'error')
        } finally {
            setSubmitting(false)
        }
    }

    return (
        <Modal
            isOpen={isOpen}
            onClose={onClose}
            ariaLabel={targetTitle}
            className={className || "z-[60] bg-black/70"}
            panelClassName="bg-[#121214] border border-[#27272a] rounded-lg w-full max-w-md shadow-2xl"
        >
            <div className="p-4 border-b border-[#27272a] flex items-center justify-between">
                <h3 className="text-white text-sm font-bold uppercase tracking-widest flex items-center gap-2">
                    <AppIcon name="warning" className="text-destructive-text text-lg" />
                    {targetTitle}
                </h3>
                <button
                    type="button"
                    aria-label="Close erase modal"
                    onClick={onClose}
                    className="text-[#a1a1aa] hover:text-white transition-colors"
                >
                    <AppIcon name="close" className="text-base" />
                </button>
            </div>

            <div className="p-4 space-y-3">
                {isLocked && (
                    <div role="alert" className="p-3 rounded bg-amber-500/10 border border-amber-500/30 text-amber-200 text-xs">
                        Tape {barcode} is WORM-locked and cannot be erased or formatted.
                    </div>
                )}

                {error && (
                    <div role="alert" className="p-3 rounded bg-destructive/15 border border-destructive/30 text-destructive-text text-xs">
                        {error}
                    </div>
                )}

                <p className="text-[11px] text-[#a1a1aa] uppercase tracking-wider font-bold mb-2">Select Erase Mode</p>
                {ERASE_MODES.map(opt => (
                    <button
                        type="button"
                        key={opt.value}
                        disabled={isLocked}
                        onClick={() => setMode(opt.value)}
                        className={`w-full text-left p-3 rounded-md border transition-all disabled:opacity-40 disabled:cursor-not-allowed ${
                            mode === opt.value
                                ? 'border-primary bg-primary/10 text-white'
                                : 'border-[#27272a] bg-[#18181b] text-[#a1a1aa] hover:border-[#3f3f46]'
                        }`}
                    >
                        <div className="flex items-center justify-between">
                            <div className="flex items-center gap-2">
                                <AppIcon name={opt.icon} className={`text-base ${mode === opt.value ? 'text-primary' : 'text-[#52525b]'}`} />
                                <span className="text-xs font-bold uppercase tracking-wider">{opt.label}</span>
                            </div>
                            <span className={`text-[10px] font-mono ${mode === opt.value ? 'text-primary' : 'text-[#52525b]'}`}>
                                {opt.time}
                            </span>
                        </div>
                        <p className="text-[10px] text-[#a1a1aa] mt-1 ml-7">{opt.desc}</p>
                    </button>
                ))}
            </div>

            <div className="p-4 border-t border-[#27272a]">
                <p className="text-[10px] text-destructive-text font-mono mb-2">
                    {isBulk
                        ? `Type BULK_WIPE to confirm erasing ${barcodes.length} tapes.`
                        : `Type the barcode "${barcode}" to confirm.`}
                </p>
                <form onSubmit={handleSubmit}>
                    <div className="flex gap-2">
                        <input
                            name="confirm"
                            type="text"
                            value={confirmText}
                            disabled={isLocked}
                            onChange={(e) => setConfirmText(e.target.value)}
                            placeholder={isBulk ? 'Type BULK_WIPE...' : 'Type barcode...'}
                            autoFocus={!isLocked}
                            className="flex-1 bg-[#18181b] border border-[#27272a] rounded px-3 py-2 text-white text-xs font-mono placeholder:text-[#3f3f46] focus:outline-none focus:border-primary disabled:opacity-40"
                        />
                        <button
                            type="submit"
                            disabled={isLocked || submitting || confirmText !== expectedConfirmation}
                            className="px-4 py-2 bg-destructive hover:bg-destructive/80 text-white rounded text-[10px] font-bold uppercase tracking-wider transition-colors disabled:opacity-40"
                        >
                            {submitting ? 'Working...' : 'Confirm'}
                        </button>
                        <button
                            type="button"
                            onClick={onClose}
                            className="px-3 py-2 text-[#a1a1aa] hover:text-white text-[10px] font-bold uppercase tracking-wider"
                        >
                            Cancel
                        </button>
                    </div>
                </form>
            </div>
        </Modal>
    )
}
