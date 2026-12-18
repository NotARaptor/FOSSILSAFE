import { useState, useEffect, useId, useMemo, useRef } from "react"
import { cn } from "@/lib/utils"
import { Modal } from "@/components/ui/Modal"
import { AppIcon } from "@/components/ui/AppIcon"
import {
    FEATURE_STATUS_META,
    FeatureStatus,
    MANUAL_GROUPS,
    MANUAL_SECTIONS,
    ManualSection,
    ManualSubsection,
} from "@/components/help/manualData"

interface HelpSystemProps {
    isOpen: boolean;
    onClose: () => void;
    initialSection?: string;
    currentRoute?: string;
}

const VALID_SECTION_IDS = new Set(MANUAL_SECTIONS.map((s) => s.id));

function subsectionMatches(sub: ManualSubsection, q: string): boolean {
    if (!q) return true;
    const haystack = [
        sub.title,
        sub.whereToFind,
        sub.purpose,
        sub.permissions,
        sub.expectedResult,
        ...(sub.prerequisites || []),
        ...(sub.procedure || []),
        ...(sub.risks || []),
        ...(sub.limitations || []),
        ...(sub.failureRecovery || []),
        ...(sub.options || []).flatMap((o) => [o.name, o.defaultVal, o.notes]),
        ...(sub.codeExamples || []).flatMap((c) => [c.label, c.code]),
    ]
        .join(" ")
        .toLowerCase();
    return haystack.includes(q);
}

function sectionMatches(section: ManualSection, q: string): boolean {
    if (!q) return true;
    const header = [section.title, section.shortTitle, section.summary, section.group, ...section.keywords]
        .join(" ")
        .toLowerCase();
    if (header.includes(q)) return true;
    return section.subsections.some((sub) => subsectionMatches(sub, q));
}

function FormattedText({ text }: { text: string }) {
    const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
    return (
        <>
            {parts.map((part, idx) => {
                if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
                    return (
                        <code
                            key={idx}
                            className="px-1 py-0.5 mx-0.5 rounded bg-[#18181b] border border-[#27272a] font-mono text-[11px] text-[#e4e4e7]"
                        >
                            {part.slice(1, -1)}
                        </code>
                    );
                }
                if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
                    return (
                        <strong key={idx} className="text-white font-semibold">
                            <FormattedText text={part.slice(2, -2)} />
                        </strong>
                    );
                }
                return <span key={idx}>{part}</span>;
            })}
        </>
    );
}

function StatusBadge({ status }: { status: FeatureStatus }) {
    if (status === 'implemented') return null;
    const meta = FEATURE_STATUS_META[status];
    if (!meta) return null;
    return (
        <span
            title={meta.description}
            className={cn(
                "inline-flex items-center px-2 py-0.5 rounded border text-[10px] font-mono font-bold uppercase tracking-wider shrink-0",
                meta.badgeClass
            )}
        >
            {meta.label}
        </span>
    );
}

export default function HelpSystem({
    isOpen,
    onClose,
    initialSection = "getting-started",
    currentRoute,
}: HelpSystemProps) {
    if (!isOpen) return null;
    return (
        <HelpSystemDialog
            key={initialSection}
            onClose={onClose}
            initialSection={initialSection}
            currentRoute={currentRoute}
        />
    );
}

function HelpSystemDialog({
    onClose,
    initialSection,
    currentRoute,
}: {
    onClose: () => void;
    initialSection: string;
    currentRoute?: string;
}) {
    const resolvedInitial = VALID_SECTION_IDS.has(initialSection) ? initialSection : MANUAL_SECTIONS[0].id;
    const [activeSectionId, setActiveSectionId] = useState<string>(resolvedInitial);
    const [searchQuery, setSearchQuery] = useState<string>("");
    const [copiedBlock, setCopiedBlock] = useState<string | null>(null);
    const [mobileNavOpen, setMobileNavOpen] = useState<boolean>(false);

    const titleId = useId();
    const contentScrollRef = useRef<HTMLDivElement>(null);
    const searchInputRef = useRef<HTMLInputElement>(null);

    useEffect(() => {
        document.body.style.overflow = "hidden";
        return () => {
            document.body.style.overflow = "unset";
        };
    }, []);

    useEffect(() => {
        if (contentScrollRef.current) {
            contentScrollRef.current.scrollTop = 0;
        }
    }, [activeSectionId]);

    // Inside manual: press "/" to focus live search
    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if (e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey) {
                const target = e.target as HTMLElement | null;
                const tag = target?.tagName?.toLowerCase();
                if (tag === "input" || tag === "textarea" || tag === "select") return;
                e.preventDefault();
                searchInputRef.current?.focus();
            }
        };
        document.addEventListener("keydown", onKey);
        return () => document.removeEventListener("keydown", onKey);
    }, []);

    const normalizedQuery = searchQuery.trim().toLowerCase();

    const filteredSections = useMemo(() => {
        if (!normalizedQuery) return MANUAL_SECTIONS;
        return MANUAL_SECTIONS.filter((sec) => sectionMatches(sec, normalizedQuery));
    }, [normalizedQuery]);

    const activeSection: ManualSection = useMemo(() => {
        return (
            filteredSections.find((s) => s.id === activeSectionId) ||
            filteredSections[0] ||
            MANUAL_SECTIONS.find((s) => s.id === activeSectionId) ||
            MANUAL_SECTIONS[0]
        );
    }, [filteredSections, activeSectionId]);

    const visibleSubsections = useMemo(() => {
        if (!normalizedQuery) return activeSection.subsections;
        const matched = activeSection.subsections.filter((sub) => subsectionMatches(sub, normalizedQuery));
        return matched.length > 0 ? matched : activeSection.subsections;
    }, [activeSection, normalizedQuery]);

    const selectSection = (sectionId: string) => {
        if (!VALID_SECTION_IDS.has(sectionId)) return;
        setActiveSectionId(sectionId);
        setMobileNavOpen(false);
    };

    const handleCopy = async (id: string, text: string) => {
        try {
            if (navigator.clipboard?.writeText) {
                await navigator.clipboard.writeText(text);
                setCopiedBlock(id);
                setTimeout(() => setCopiedBlock((prev) => (prev === id ? null : prev)), 1500);
            }
        } catch {
            // Clipboard unavailable in constrained environments; ignore silently.
        }
    };

    return (
        <Modal
            isOpen={true}
            onClose={onClose}
            titleId={titleId}
            className="z-[100] justify-end p-0 bg-black/60"
            panelClassName="w-full max-w-[1120px] h-full bg-[#09090b] border-l border-[#27272a] shadow-2xl flex flex-col"
        >
            {/* Header */}
            <div className="flex items-center justify-between px-4 py-3.5 md:px-6 md:py-4 border-b border-[#27272a] bg-[#121214] shrink-0 gap-3">
                <div className="flex items-center gap-3 min-w-0">
                    <button
                        type="button"
                        aria-label={mobileNavOpen ? "Hide manual navigation" : "Show manual navigation"}
                        aria-expanded={mobileNavOpen}
                        onClick={() => setMobileNavOpen((prev) => !prev)}
                        className="md:hidden p-1.5 rounded border border-[#27272a] bg-[#18181b] text-[#e4e4e7] hover:text-white"
                    >
                        <AppIcon name="menu" className="text-lg" />
                    </button>
                    <AppIcon name="menu_book" className="text-primary text-xl md:text-2xl shrink-0" />
                    <div className="min-w-0">
                        <h2 id={titleId} className="text-sm md:text-lg font-bold text-white uppercase tracking-wide truncate">
                            FossilSafe Operator Manual
                        </h2>
                        {currentRoute && (
                            <p className="text-[10px] font-mono text-[#a1a1aa] truncate">
                                Route context: <span className="text-primary">{currentRoute}</span> · Offline bundled reference
                            </p>
                        )}
                    </div>
                </div>
                <button
                    type="button"
                    aria-label="Close operator manual"
                    onClick={onClose}
                    className="p-1.5 rounded text-[#a1a1aa] hover:text-white hover:bg-white/5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
                >
                    <AppIcon name="close" className="text-xl" />
                </button>
            </div>

            {/* Body */}
            <div className="flex flex-col md:flex-row flex-1 min-h-0 overflow-hidden">
                {/* Sidebar Navigation + Search */}
                <aside
                    aria-label="Operator Manual Navigation"
                    className={cn(
                        "w-full md:w-72 bg-[#0c0c0e] border-b md:border-b-0 md:border-r border-[#27272a] flex flex-col shrink-0 min-h-0",
                        mobileNavOpen ? "max-h-80 md:max-h-none flex" : "hidden md:flex"
                    )}
                >
                    <div className="p-3 border-b border-[#27272a] shrink-0 space-y-2">
                        <div className="relative flex items-center">
                            <AppIcon name="search" className="text-sm text-[#a1a1aa] absolute left-2.5 pointer-events-none" />
                            <input
                                ref={searchInputRef}
                                type="search"
                                value={searchQuery}
                                onChange={(e) => setSearchQuery(e.target.value)}
                                aria-label="Search operator manual"
                                placeholder="Search topics, CLI, flags (/)"
                                className="w-full h-9 pl-8 pr-8 rounded border border-[#27272a] bg-[#121214] text-xs text-white placeholder-[#71717a] focus:border-primary focus:outline-none"
                            />
                            {searchQuery && (
                                <button
                                    type="button"
                                    aria-label="Clear manual search"
                                    onClick={() => setSearchQuery("")}
                                    className="absolute right-2 text-[#a1a1aa] hover:text-white"
                                >
                                    <AppIcon name="close" className="text-sm" />
                                </button>
                            )}
                        </div>
                        {normalizedQuery && (
                            <div className="text-[10px] font-mono text-[#a1a1aa]">
                                {filteredSections.length} matching {filteredSections.length === 1 ? "section" : "sections"}
                            </div>
                        )}
                    </div>

                    <div className="flex-1 overflow-y-auto custom-scrollbar py-2 space-y-4">
                        {filteredSections.length === 0 ? (
                            <div className="px-4 py-6 text-center space-y-2">
                                <AppIcon name="search_off" className="text-2xl text-[#71717a] mx-auto" />
                                <p className="text-xs text-[#a1a1aa]">No manual entries matched &ldquo;{searchQuery}&rdquo;.</p>
                                <button
                                    type="button"
                                    onClick={() => setSearchQuery("")}
                                    className="px-2.5 py-1 rounded border border-[#27272a] text-[10px] font-mono uppercase text-primary hover:bg-white/5"
                                >
                                    Reset Search
                                </button>
                            </div>
                        ) : (
                            MANUAL_GROUPS.map((group) => {
                                const items = filteredSections.filter((s) => s.group === group);
                                if (items.length === 0) return null;
                                return (
                                    <div key={group} className="space-y-1">
                                        <div className="px-4 text-[10px] font-mono font-bold uppercase tracking-widest text-[#71717a]">
                                            {group}
                                        </div>
                                        {items.map((sec) => {
                                            const active = activeSection.id === sec.id;
                                            return (
                                                <button
                                                    type="button"
                                                    key={sec.id}
                                                    data-section-id={sec.id}
                                                    aria-current={active ? "page" : undefined}
                                                    onClick={() => selectSection(sec.id)}
                                                    className={cn(
                                                        "w-full px-4 py-2.5 flex items-center gap-2.5 text-left text-xs transition-colors border-l-2 focus-visible:outline-none focus-visible:bg-white/10",
                                                        active
                                                            ? "bg-white/5 text-primary border-primary font-semibold"
                                                            : "text-[#a1a1aa] border-transparent hover:text-white hover:bg-white/5"
                                                    )}
                                                >
                                                    <AppIcon name={sec.icon} className="text-base shrink-0" />
                                                    <span className="truncate">{sec.shortTitle}</span>
                                                </button>
                                            );
                                        })}
                                    </div>
                                );
                            })
                        )}
                    </div>
                </aside>

                {/* Main Content */}
                <div
                    ref={contentScrollRef}
                    data-testid="manual-content-scroll"
                    className="flex-1 overflow-y-auto p-5 md:p-8 custom-scrollbar bg-[#09090b] space-y-6"
                >
                    {/* Active Section Header */}
                    <div className="border-b border-[#27272a] pb-4 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="text-[10px] font-mono uppercase tracking-widest text-primary">
                                {activeSection.group}
                            </span>
                            {activeSection.routePaths.length > 0 && (
                                <span className="text-[10px] font-mono text-[#a1a1aa]">
                                    Routes: {activeSection.routePaths.join(", ")}
                                </span>
                            )}
                        </div>
                        <h3 className="text-xl md:text-2xl font-bold text-white tracking-wide flex items-center gap-2.5">
                            <AppIcon name={activeSection.icon} className="text-primary text-xl shrink-0" />
                            <FormattedText text={activeSection.title} />
                        </h3>
                        <p className="text-sm text-[#a1a1aa] leading-relaxed"><FormattedText text={activeSection.summary} /></p>
                    </div>

                    {/* Subsection Jump Pills */}
                    {visibleSubsections.length > 1 && (
                        <div className="flex flex-wrap gap-2">
                            {visibleSubsections.map((sub) => (
                                <a
                                    key={sub.id}
                                    href={`#manual-sub-${sub.id}`}
                                    className="px-2.5 py-1 rounded border border-[#27272a] bg-[#121214] text-[11px] text-[#d4d4d8] hover:border-primary/50 hover:text-white transition-colors"
                                >
                                    <FormattedText text={sub.title} />
                                </a>
                            ))}
                        </div>
                    )}

                    {/* Subsections */}
                    <div className="space-y-6">
                        {visibleSubsections.map((sub) => (
                            <section
                                key={sub.id}
                                id={`manual-sub-${sub.id}`}
                                className="rounded-lg border border-[#27272a] bg-[#121214] p-4 md:p-5 space-y-4"
                            >
                                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[#27272a] pb-3">
                                    <h4 className="text-base font-bold text-white tracking-wide"><FormattedText text={sub.title} /></h4>
                                    <StatusBadge status={sub.status} />
                                </div>

                                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                                    <div className="bg-[#0c0c0e] border border-[#27272a] rounded p-3">
                                        <div className="text-[10px] font-mono uppercase tracking-wider text-[#71717a] mb-1">
                                            Where to Find It
                                        </div>
                                        <div className="text-[#e4e4e7] leading-relaxed"><FormattedText text={sub.whereToFind} /></div>
                                    </div>
                                    <div className="bg-[#0c0c0e] border border-[#27272a] rounded p-3">
                                        <div className="text-[10px] font-mono uppercase tracking-wider text-[#71717a] mb-1">
                                            Required Permissions
                                        </div>
                                        <div className="text-[#e4e4e7] leading-relaxed"><FormattedText text={sub.permissions} /></div>
                                    </div>
                                </div>

                                <div className="text-xs text-[#d4d4d8] leading-relaxed space-y-1">
                                    <span className="font-mono text-[10px] uppercase tracking-wider text-[#71717a] block">
                                        Purpose & Expected Result
                                    </span>
                                    <p><FormattedText text={sub.purpose} /></p>
                                    <p className="text-[#a1a1aa]">
                                        <strong className="text-white font-semibold">Expected result:</strong> <FormattedText text={sub.expectedResult} />
                                    </p>
                                </div>

                                {sub.prerequisites && sub.prerequisites.length > 0 && (
                                    <div className="text-xs space-y-1">
                                        <div className="font-mono text-[10px] uppercase tracking-wider text-[#71717a]">
                                            Prerequisites
                                        </div>
                                        <ul className="list-disc pl-5 space-y-1 text-[#d4d4d8]">
                                            {sub.prerequisites.map((p, idx) => (
                                                <li key={idx}><FormattedText text={p} /></li>
                                            ))}
                                        </ul>
                                    </div>
                                )}

                                {sub.options && sub.options.length > 0 && (
                                    <div className="space-y-1.5">
                                        <div className="font-mono text-[10px] uppercase tracking-wider text-[#71717a]">
                                            Options & Defaults
                                        </div>
                                        <div className="overflow-x-auto rounded border border-[#27272a]">
                                            <table className="w-full text-left text-xs border-collapse">
                                                <thead className="bg-[#18181b] text-[#a1a1aa] text-[10px] font-mono uppercase">
                                                    <tr>
                                                        <th className="px-3 py-2 border-b border-[#27272a]">Control / Field</th>
                                                        <th className="px-3 py-2 border-b border-[#27272a]">Default / State</th>
                                                        <th className="px-3 py-2 border-b border-[#27272a]">Behavior Notes</th>
                                                    </tr>
                                                </thead>
                                                <tbody className="divide-y divide-[#27272a] bg-[#0c0c0e]">
                                                    {sub.options.map((opt) => (
                                                        <tr key={opt.name}>
                                                            <td className="px-3 py-2 font-mono text-white whitespace-nowrap"><FormattedText text={opt.name} /></td>
                                                            <td className="px-3 py-2 font-mono text-primary whitespace-nowrap"><FormattedText text={opt.defaultVal} /></td>
                                                            <td className="px-3 py-2 text-[#d4d4d8]"><FormattedText text={opt.notes} /></td>
                                                        </tr>
                                                    ))}
                                                </tbody>
                                            </table>
                                        </div>
                                    </div>
                                )}

                                {sub.procedure && sub.procedure.length > 0 && (
                                    <div className="text-xs space-y-1">
                                        <div className="font-mono text-[10px] uppercase tracking-wider text-[#71717a]">
                                            Standard Procedure
                                        </div>
                                        <ol className="list-decimal pl-5 space-y-1 text-[#d4d4d8]">
                                            {sub.procedure.map((step, idx) => (
                                                <li key={idx}><FormattedText text={step} /></li>
                                            ))}
                                        </ol>
                                    </div>
                                )}

                                {sub.risks && sub.risks.length > 0 && (
                                    <div className="rounded border border-amber-500/30 bg-amber-500/10 p-3 text-xs space-y-1">
                                        <div className="font-mono text-[10px] font-bold uppercase tracking-wider text-amber-300 flex items-center gap-1.5">
                                            <AppIcon name="warning" className="text-sm" />
                                            Operational Risks & Safety
                                        </div>
                                        <ul className="list-disc pl-5 space-y-1 text-amber-100/90">
                                            {sub.risks.map((r, idx) => (
                                                <li key={idx}><FormattedText text={r} /></li>
                                            ))}
                                        </ul>
                                    </div>
                                )}

                                {sub.limitations && sub.limitations.length > 0 && (
                                    <div className="rounded border border-[#27272a] bg-[#0c0c0e] p-3 text-xs space-y-1">
                                        <div className="font-mono text-[10px] font-bold uppercase tracking-wider text-sky-300">
                                            Known Limitations & Alpha Boundaries
                                        </div>
                                        <ul className="list-disc pl-5 space-y-1 text-[#d4d4d8]">
                                            {sub.limitations.map((lim, idx) => (
                                                <li key={idx}><FormattedText text={lim} /></li>
                                            ))}
                                        </ul>
                                    </div>
                                )}

                                {sub.failureRecovery && sub.failureRecovery.length > 0 && (
                                    <div className="text-xs space-y-1">
                                        <div className="font-mono text-[10px] uppercase tracking-wider text-[#71717a]">
                                            Failure Recovery
                                        </div>
                                        <ul className="list-disc pl-5 space-y-1 text-[#a1a1aa]">
                                            {sub.failureRecovery.map((rec, idx) => (
                                                <li key={idx}><FormattedText text={rec} /></li>
                                            ))}
                                        </ul>
                                    </div>
                                )}

                                {sub.codeExamples && sub.codeExamples.length > 0 && (
                                    <div className="space-y-2">
                                        {sub.codeExamples.map((ex, idx) => {
                                            const blockKey = `${sub.id}-${idx}`;
                                            return (
                                                <div key={blockKey} className="rounded border border-[#27272a] bg-black overflow-hidden">
                                                    <div className="flex items-center justify-between px-3 py-1.5 bg-[#18181b] border-b border-[#27272a]">
                                                        <span className="text-[10px] font-mono uppercase text-[#a1a1aa]">{ex.label}</span>
                                                        <button
                                                            type="button"
                                                            onClick={() => void handleCopy(blockKey, ex.code)}
                                                            className="text-[10px] font-mono text-primary hover:underline flex items-center gap-1"
                                                        >
                                                            <AppIcon name={copiedBlock === blockKey ? "check" : "copy"} className="text-xs" />
                                                            {copiedBlock === blockKey ? "Copied" : "Copy"}
                                                        </button>
                                                    </div>
                                                    <pre className="p-3 text-[11px] font-mono text-[#e4e4e7] overflow-x-auto leading-relaxed">
                                                        <code>{ex.code}</code>
                                                    </pre>
                                                </div>
                                            );
                                        })}
                                    </div>
                                )}

                                {sub.relatedSections && sub.relatedSections.length > 0 && (
                                    <div className="flex flex-wrap items-center gap-2 pt-1">
                                        <span className="text-[10px] font-mono uppercase tracking-wider text-[#71717a]">
                                            Related:
                                        </span>
                                        {sub.relatedSections.map((relId) => {
                                            const target = MANUAL_SECTIONS.find((s) => s.id === relId);
                                            if (!target) return null;
                                            return (
                                                <button
                                                    type="button"
                                                    key={relId}
                                                    onClick={() => selectSection(relId)}
                                                    className="px-2 py-0.5 rounded border border-[#27272a] bg-[#0c0c0e] text-[11px] text-primary hover:bg-primary/10 transition-colors"
                                                >
                                                    {target.shortTitle}
                                                </button>
                                            );
                                        })}
                                    </div>
                                )}
                            </section>
                        ))}
                    </div>
                </div>
            </div>
        </Modal>
    );
}
