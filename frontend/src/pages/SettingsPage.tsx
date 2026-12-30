import React, { useState, useEffect, useCallback, useRef } from "react"
import { useSearchParams } from "react-router-dom"
import { cn } from "@/lib/utils"
import { useDemoMode } from "@/lib/demoModeData"
import { Tape } from "@/lib/api"
import { useToast } from "@/contexts/toastStore"
import AddUserModal from "@/components/AddUserModal"
import CatalogExportModal from "@/components/maintenance/CatalogExportModal"
import AddSourceModal from "@/components/AddSourceModal"
import ConfirmationModal from "@/components/ui/ConfirmationModal"
import WebhooksPanel from "@/components/WebhooksPanel"
import AutopilotPanel from "@/components/settings/AutopilotPanel"
import { HardwareKeysPanel } from "@/components/settings/HardwareKeysPanel"
import GeneralTab from "@/components/settings/GeneralTab"
import SourcesTab from "@/components/settings/SourcesTab"
import UsersTab from "@/components/settings/UsersTab"
import SsoTab from "@/components/settings/SsoTab"
import NotificationsTab from "@/components/settings/NotificationsTab"
import AuditLogTab from "@/components/settings/AuditLogTab"
import DiagnosticsTab from "@/components/settings/DiagnosticsTab"
import MaintenanceTab from "@/components/settings/MaintenanceTab"
import { ConfirmModalRequest } from "@/components/settings/types"

const TABS = [
    'General',
    'Sources',
    'Users',
    'SSO/OIDC',
    'Automation',
    'Notifications',
    'Audit Log',
    'Diagnostics',
    'Maintenance',
]

class SettingsTabErrorBoundary extends React.Component<
    { children: React.ReactNode; tabName: string; onReturnGeneral: () => void },
    { hasError: boolean; error: Error | null }
> {
    constructor(props: { children: React.ReactNode; tabName: string; onReturnGeneral: () => void }) {
        super(props)
        this.state = { hasError: false, error: null }
    }

    static getDerivedStateFromError(error: Error) {
        return { hasError: true, error }
    }

    render() {
        if (this.state.hasError) {
            return (
                <div role="alert" className="p-6 rounded-lg border border-destructive/30 bg-destructive/10 space-y-3">
                    <h3 className="text-sm font-bold text-destructive-text uppercase tracking-wider">
                        {this.props.tabName} Section Error
                    </h3>
                    <p className="text-xs text-[#e4e4e7]">
                        {this.state.error?.message || 'An error occurred rendering this settings section.'}
                    </p>
                    <div className="flex gap-3">
                        <button
                            type="button"
                            onClick={() => this.setState({ hasError: false, error: null })}
                            className="px-3 py-1.5 rounded bg-[#18181b] border border-[#27272a] text-white text-xs font-bold uppercase"
                        >
                            Retry Section
                        </button>
                        <button
                            type="button"
                            onClick={this.props.onReturnGeneral}
                            className="px-3 py-1.5 rounded bg-primary text-black text-xs font-bold uppercase"
                        >
                            Back to General
                        </button>
                    </div>
                </div>
            )
        }
        return this.props.children
    }
}

export default function SettingsPage() {
    const [searchParams, setSearchParams] = useSearchParams()
    const tabParam = searchParams.get('tab')

    const initialTab = tabParam && TABS.includes(tabParam) ? tabParam : 'General'
    const [activeTab, setActiveTab] = useState(initialTab)

    useEffect(() => {
        if (tabParam && TABS.includes(tabParam)) {
            queueMicrotask(() => setActiveTab(tabParam))
        }
    }, [tabParam])

    const handleTabChange = (tab: string) => {
        setActiveTab(tab)
        setSearchParams({ tab })
    }

    const { isDemoMode, toggleDemoMode } = useDemoMode()
    const { showToast } = useToast()

    const [showUserModal, setShowUserModal] = useState(false)
    const [showSourceModal, setShowSourceModal] = useState(false)
    const [exportModalState, setExportModalState] = useState<{ isOpen: boolean; tapes: Tape[] }>({
        isOpen: false,
        tapes: [],
    })
    const [usersRefreshKey, setUsersRefreshKey] = useState(0)
    const [sourcesRefreshKey, setSourcesRefreshKey] = useState(0)

    const [confirmModal, setConfirmModal] = useState<ConfirmModalRequest & { isOpen: boolean }>({
        isOpen: false,
        title: '',
        message: '',
        onConfirm: () => {},
        variant: 'info',
    })

    const confirmAcceptedRef = useRef(false)
    const openConfirm = useCallback((config: ConfirmModalRequest) => {
        confirmAcceptedRef.current = false
        setConfirmModal({ ...config, isOpen: true })
    }, [])

    return (
        <div className="flex flex-col gap-8">
            <header className="flex items-center justify-between">
                <div>
                    <h1 className="text-xl font-bold tracking-tight text-white uppercase antialiased">System Settings</h1>
                    <div className="flex items-center gap-2 mt-1">
                        {isDemoMode && (
                            <span className="px-1.5 py-0.5 rounded text-[9px] font-mono font-bold bg-warning/10 text-warning border border-warning/20 uppercase tracking-widest">
                                Demo Mode
                            </span>
                        )}
                    </div>
                </div>
            </header>

            <div className="flex border-b border-[#27272a] -mx-4 md:-mx-6 px-4 md:px-6 overflow-x-auto">
                {TABS.map(tab => (
                    <button
                        type="button"
                        key={tab}
                        onClick={() => handleTabChange(tab)}
                        className={cn(
                            "px-5 py-4 text-[10px] font-bold uppercase tracking-[0.18em] transition-all border-b-2 whitespace-nowrap shrink-0",
                            activeTab === tab ? "text-primary border-primary bg-primary/5" : "text-[#a1a1aa] border-transparent hover:text-white"
                        )}
                    >
                        {tab}
                    </button>
                ))}
            </div>

            <SettingsTabErrorBoundary
                key={activeTab}
                tabName={activeTab}
                onReturnGeneral={() => handleTabChange('General')}
            >
                {activeTab === 'General' && (
                    <GeneralTab isDemoMode={isDemoMode} toggleDemoMode={toggleDemoMode} />
                )}

                {activeTab === 'Sources' && (
                    <SourcesTab
                        isDemoMode={isDemoMode}
                        openConfirm={openConfirm}
                        onOpenAddSource={() => setShowSourceModal(true)}
                        refreshKey={sourcesRefreshKey}
                    />
                )}

                {activeTab === 'Users' && (
                    <UsersTab
                        isDemoMode={isDemoMode}
                        openConfirm={openConfirm}
                        onOpenAddUser={() => setShowUserModal(true)}
                        refreshKey={usersRefreshKey}
                    />
                )}

                {activeTab === 'SSO/OIDC' && <SsoTab isDemoMode={isDemoMode} />}

                {activeTab === 'Notifications' && <NotificationsTab isDemoMode={isDemoMode} />}

                {activeTab === 'Automation' && (
                    <div className="space-y-6">
                        <AutopilotPanel />
                        <WebhooksPanel />
                    </div>
                )}

                {activeTab === 'Audit Log' && <AuditLogTab isDemoMode={isDemoMode} />}

                {activeTab === 'Diagnostics' && <DiagnosticsTab />}

                {activeTab === 'Maintenance' && (
                    <div className="space-y-6">
                        <HardwareKeysPanel />
                        <MaintenanceTab
                            isDemoMode={isDemoMode}
                            openConfirm={openConfirm}
                            onOpenExportModal={(tapes) => setExportModalState({ isOpen: true, tapes })}
                        />
                    </div>
                )}
            </SettingsTabErrorBoundary>

            <AddUserModal
                isOpen={showUserModal}
                onClose={() => setShowUserModal(false)}
                onSuccess={() => {
                    showToast('User account created', 'success')
                    if (!isDemoMode) {
                        setUsersRefreshKey((k) => k + 1)
                    }
                }}
            />

            <CatalogExportModal
                isOpen={exportModalState.isOpen}
                onClose={() => setExportModalState(prev => ({ ...prev, isOpen: false }))}
                tapes={exportModalState.tapes}
            />

            <AddSourceModal
                isOpen={showSourceModal}
                onClose={() => setShowSourceModal(false)}
                onSuccess={() => setSourcesRefreshKey((k) => k + 1)}
            />

            <ConfirmationModal
                isOpen={confirmModal.isOpen}
                onClose={() => {
                    const wasAccepted = confirmAcceptedRef.current
                    confirmAcceptedRef.current = false
                    if (!wasAccepted) {
                        confirmModal.onCancel?.()
                    }
                    setConfirmModal(prev => ({ ...prev, isOpen: false }))
                }}
                onConfirm={() => {
                    confirmAcceptedRef.current = true
                    confirmModal.onConfirm()
                }}
                title={confirmModal.title}
                message={confirmModal.message}
                variant={confirmModal.variant}
                confirmText={confirmModal.confirmText}
            />
        </div>
    )
}
