import { useRef, useEffect, useState } from "react"
import { GraphData, GraphNode } from "@/lib/api"

interface BackupSetTopologyProps {
    data: GraphData
}

export default function BackupSetTopology({ data }: BackupSetTopologyProps) {
    const containerRef = useRef<HTMLDivElement>(null)
    const [dimensions, setDimensions] = useState({ width: 0, height: 0 })
    const [focusedNode, setFocusedNode] = useState<string | null>(null)

    useEffect(() => {
        const el = containerRef.current
        if (!el) return

        const updateDimensions = () => {
            if (containerRef.current) {
                setDimensions({
                    width: containerRef.current.clientWidth,
                    height: containerRef.current.clientHeight
                })
            }
        }

        updateDimensions()
        const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(updateDimensions) : null
        ro?.observe(el)
        window.addEventListener('resize', updateDimensions)
        return () => {
            ro?.disconnect()
            window.removeEventListener('resize', updateDimensions)
        }
    }, [])

    const nodes = data?.nodes || []
    const edges = data?.edges || []

    const layers: Record<string, GraphNode[]> = {
        set: nodes.filter(n => n.type === 'set'),
        snapshot: nodes.filter(n => n.type === 'snapshot'),
        tape: nodes.filter(n => n.type === 'tape')
    }

    const tapeNodes = layers.tape
    const verifiedCount = tapeNodes.filter(n => n.trust === 'verified').length
    const untrustedCount = tapeNodes.filter(n => n.trust === 'untrusted' || n.trust === 'partial').length
    const onlineCount = tapeNodes.filter(n => n.trust === 'online').length

    let chainSummaryLabel = 'No Media Linked'
    let chainSummaryTone = 'text-[#a1a1aa]'
    if (tapeNodes.length > 0) {
        if (untrustedCount > 0) {
            chainSummaryLabel = `Attention Required (${untrustedCount} Unverified/Partial)`
            chainSummaryTone = 'text-amber-400'
        } else if (verifiedCount === tapeNodes.length) {
            chainSummaryLabel = `Verified Chain (${verifiedCount}/${tapeNodes.length} Audited)`
            chainSummaryTone = 'text-primary'
        } else if (verifiedCount > 0) {
            chainSummaryLabel = `Partially Verified (${verifiedCount}/${tapeNodes.length} Verified)`
            chainSummaryTone = 'text-amber-300'
        } else if (onlineCount > 0) {
            chainSummaryLabel = `Unverified Media (${onlineCount}/${tapeNodes.length} Online)`
            chainSummaryTone = 'text-blue-400'
        } else {
            chainSummaryLabel = `Verification State Unknown (${tapeNodes.length})`
            chainSummaryTone = 'text-[#a1a1aa]'
        }
    }

    const nodePositions: Record<string, { x: number, y: number }> = {}

    if (dimensions.width > 0 && dimensions.height > 0) {
        const padding = 60
        const layerSpacing = (dimensions.height - padding * 2) / 2

        layers.set.forEach((node, i) => {
            const x = dimensions.width / 2 + (i - (layers.set.length - 1) / 2) * 200
            nodePositions[node.id] = { x, y: padding }
        })

        layers.snapshot.forEach((node, i) => {
            const x = (dimensions.width / (layers.snapshot.length + 1)) * (i + 1)
            nodePositions[node.id] = { x, y: padding + layerSpacing }
        })

        layers.tape.forEach((node, i) => {
            const x = (dimensions.width / (layers.tape.length + 1)) * (i + 1)
            nodePositions[node.id] = { x, y: padding + layerSpacing * 2 }
        })
    }

    return (
        <div ref={containerRef} className="w-full h-full relative cursor-crosshair overflow-hidden">
            {dimensions.width > 0 && (
                <svg
                    width={dimensions.width}
                    height={dimensions.height}
                    className="absolute inset-0"
                    role="img"
                    aria-label={`Backup set topology graph: ${chainSummaryLabel}`}
                >
                    <defs>
                        <filter id="glow" x="-20%" y="-20%" width="140%" height="140%">
                            <feGaussianBlur stdDeviation="3" result="blur" />
                            <feComposite in="SourceGraphic" in2="blur" operator="over" />
                        </filter>
                    </defs>

                    {edges.map(edge => {
                        const start = nodePositions[edge.source]
                        const end = nodePositions[edge.target]
                        if (!start || !end) return null

                        const isHighlighted = focusedNode === edge.source || focusedNode === edge.target

                        return (
                            <g key={edge.id}>
                                <path
                                    d={`M ${start.x} ${start.y} C ${start.x} ${(start.y + end.y) / 2}, ${end.x} ${(start.y + end.y) / 2}, ${end.x} ${end.y}`}
                                    stroke={isHighlighted ? "#19e664" : "#27272a"}
                                    strokeWidth={isHighlighted ? 2 : 1}
                                    fill="none"
                                    className="transition-all duration-300"
                                />
                            </g>
                        )
                    })}

                    {nodes.map(node => {
                        const pos = nodePositions[node.id]
                        if (!pos) return null

                        const isFocused = focusedNode === node.id

                        let nodeColor = "#a1a1aa"
                        let trustBadge: string = node.type

                        if (node.type === 'set') {
                            nodeColor = "#19e664"
                            trustBadge = 'set'
                        } else if (node.type === 'snapshot') {
                            nodeColor = "#ffffff"
                            trustBadge = 'snapshot'
                        } else if (node.type === 'tape') {
                            if (node.trust === 'verified') {
                                nodeColor = "#19e664"
                                trustBadge = 'verified'
                            } else if (node.trust === 'online') {
                                nodeColor = "#3b82f6"
                                trustBadge = 'online (unverified)'
                            } else if (node.trust === 'untrusted' || node.trust === 'partial') {
                                nodeColor = "#f59e0b"
                                trustBadge = node.trust
                            } else {
                                nodeColor = "#a1a1aa"
                                trustBadge = 'unknown'
                            }
                        }

                        return (
                            <g
                                key={node.id}
                                transform={`translate(${pos.x}, ${pos.y})`}
                                tabIndex={0}
                                role="button"
                                aria-label={`${node.label} (${trustBadge})`}
                                onMouseEnter={() => setFocusedNode(node.id)}
                                onMouseLeave={() => setFocusedNode(null)}
                                onFocus={() => setFocusedNode(node.id)}
                                onBlur={() => setFocusedNode(null)}
                                className="cursor-pointer outline-none"
                            >
                                {isFocused && (
                                    <circle r="25" fill={nodeColor} opacity="0.18" filter="url(#glow)" />
                                )}

                                <circle
                                    r={node.type === 'set' ? 12 : 8}
                                    fill="#121214"
                                    stroke={nodeColor}
                                    strokeWidth={isFocused ? 3 : 2}
                                    className="transition-all duration-300"
                                />

                                <circle r="3" fill={nodeColor} />

                                <text
                                    y={node.type === 'set' ? -25 : 25}
                                    textAnchor="middle"
                                    fill={isFocused ? "white" : "#a1a1aa"}
                                    className="text-[10px] font-mono font-bold uppercase tracking-wider select-none transition-colors"
                                >
                                    {node.label}
                                </text>

                                {isFocused && (
                                    <g transform="translate(0, 40)">
                                        <rect
                                            x="-64"
                                            y="-10"
                                            width="128"
                                            height="20"
                                            rx="4"
                                            fill="#18181b"
                                            stroke="#27272a"
                                        />
                                        <text
                                            textAnchor="middle"
                                            dy="4"
                                            fill="#e4e4e7"
                                            className="text-[9px] font-mono uppercase tracking-wider"
                                        >
                                            {trustBadge}
                                        </text>
                                    </g>
                                )}
                            </g>
                        )
                    })}
                </svg>
            )}

            <div className="absolute bottom-6 right-6 bg-black/75 backdrop-blur-md border border-[#27272a] p-4 rounded flex flex-col gap-2.5">
                <div className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-[0.2em] mb-0.5">Media Trust</div>
                <div className="flex items-center gap-3">
                    <div className="size-2 rounded-full bg-primary"></div>
                    <span className="text-[10px] font-mono text-white uppercase tracking-wider">Verified</span>
                </div>
                <div className="flex items-center gap-3">
                    <div className="size-2 rounded-full bg-blue-500"></div>
                    <span className="text-[10px] font-mono text-white uppercase tracking-wider">Online (Unverified)</span>
                </div>
                <div className="flex items-center gap-3">
                    <div className="size-2 rounded-full bg-amber-500"></div>
                    <span className="text-[10px] font-mono text-white uppercase tracking-wider">Partial / Untrusted</span>
                </div>
                <div className="flex items-center gap-3">
                    <div className="size-2 rounded-full bg-[#a1a1aa]"></div>
                    <span className="text-[10px] font-mono text-white uppercase tracking-wider">Unknown State</span>
                </div>
            </div>

            <div className="absolute top-6 left-6 text-[10px] font-mono uppercase tracking-[0.2em] flex flex-col gap-1">
                <span className="text-[#a1a1aa]">[Topology Map]</span>
                <span className={chainSummaryTone}>{chainSummaryLabel}</span>
            </div>
        </div>
    )
}
