import { Link, Outlet, useLocation, useNavigate } from "react-router-dom"
import React, { useState, useEffect } from "react"
import { cn } from "@/lib/utils"
import { api, ApiResponse, SystemInfo, Tape, Job, Drive } from "@/lib/api"
import HelpSystem from "@/components/HelpSystem"
import { useDemoMode } from "@/lib/demoModeData"
import { useAuth } from "@/contexts/authStore"
import { useSocket } from "@/contexts/socketStore"
import { useToast } from "@/contexts/toastStore"
import { formatStorageBytes, isActiveJobStatus } from "@/lib/format"
import { isCleaningTape, isPlaceholderTape } from "@/lib/media"
import { AppIcon } from "@/components/ui/AppIcon"

const NavLink = ({ to, icon, label, onNavigate }: { to: string; icon: string; label: string; onNavigate?: () => void }) => {
    const location = useLocation();
    const isActive = location.pathname === to;

    return (
        <Link
            to={to}
            aria-label={label}
            onClick={onNavigate}
            className={cn(
                "h-10 w-full flex items-center justify-start md:justify-center gap-3 md:gap-0 px-3 md:px-0 rounded-md transition-all relative group",
                isActive
                    ? "bg-primary/10 text-primary border border-primary/20"
                    : "text-muted-foreground hover:text-foreground hover:bg-white/5"
            )}
        >
            <AppIcon name={icon} className="text-[20px]" />
            <span className="md:hidden text-xs font-semibold tracking-wide">{label}</span>
            <div className="hidden md:block absolute left-14 ml-2 px-2 py-1 bg-[#121214] border border-[#27272a] rounded text-[10px] uppercase font-bold text-white opacity-0 group-hover:opacity-100 transition-opacity pointer-events-none whitespace-nowrap z-50 shadow-xl">
                {label}
            </div>
        </Link>
    )
}

type SystemStatus = 'online' | 'warning' | 'offline';

const getStatusConfig = (systemStatus: SystemStatus) => {
    switch (systemStatus) {
        case 'online':
            return {
                label: 'System Online',
                bgClass: 'bg-primary/10 border-primary/20',
                dotClass: 'bg-primary shadow-[0_0_8px_rgba(25,230,100,0.6)]',
                textClass: 'text-primary'
            };
        case 'warning':
            return {
                label: 'Minor Issues',
                bgClass: 'bg-warning/10 border-warning/20',
                dotClass: 'bg-warning shadow-[0_0_8px_rgba(234,179,8,0.6)]',
                textClass: 'text-warning'
            };
        case 'offline':
        default:
            return {
                label: 'System Offline',
                bgClass: 'bg-destructive border-destructive shadow-[0_0_20px_rgba(239,68,68,0.5)]',
                dotClass: 'bg-white shadow-[0_0_8px_rgba(255,255,255,0.8)] animate-ping',
                textClass: 'text-white font-extrabold'
            };
    }
};

interface TickerStatItem {
    label: string
    value: string | number
    icon: string
    urgent?: boolean
}

const SystemTicker = React.memo(({ stats, paused }: { stats: TickerStatItem[]; paused: boolean }) => {
    return (
        <div className="relative flex items-center h-full overflow-hidden flex-1 group transition-all min-w-0">
            {/* Fade edges */}
            <div className="absolute inset-y-0 left-0 w-12 bg-gradient-to-r from-[#0c0c0e] via-[#0c0c0e]/80 to-transparent z-10 pointer-events-none"></div>
            <div className="absolute inset-y-0 right-0 w-12 bg-gradient-to-l from-[#0c0c0e] via-[#0c0c0e]/80 to-transparent z-10 pointer-events-none"></div>

            <div className={cn(
                "flex whitespace-nowrap animate-ticker group-hover:[animation-play-state:paused] py-1 will-change-transform",
                paused && "animate-ticker-paused"
            )}>
                {[...stats, ...stats, ...stats].map((item, i) => (
                    <div key={i} className="flex items-center gap-2 px-5 border-r border-white/10 last:border-r-0 w-[230px] shrink-0 justify-start">
                        <AppIcon name={item.icon} className={cn("text-[12px] shrink-0", item.urgent ? "text-warning animate-pulse" : "text-[#a1a1aa]")} />
                        <span className="text-[10px] font-bold text-[#a1a1aa] uppercase tracking-wider shrink-0">{item.label}:</span>
                        <span className={cn("text-[10px] font-mono font-bold tracking-wider truncate shrink-0", item.urgent ? "text-warning" : "text-[#e4e4e7]")}>{item.value}</span>
                    </div>
                ))}
            </div>
        </div>
    );
});

export default function AppLayout() {
    const navigate = useNavigate();
    const { isDemoMode } = useDemoMode();
    const { socket } = useSocket();
    const { showToast } = useToast();
    const { logout, user } = useAuth();
    const [systemStatus, setSystemStatus] = useState<SystemStatus>('offline');
    const [showUserMenu, setShowUserMenu] = useState(false);
    const [showHelp, setShowHelp] = useState(false);
    const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
    const [tickerPaused, setTickerPaused] = useState(false);
    const [tapeChangeAlert, setTapeChangeAlert] = useState<{ barcode?: string; message?: string } | null>(null);
    const [stats, setStats] = useState<TickerStatItem[]>(Array(7).fill({ label: 'LOADING', value: '---', icon: 'refresh' }));

    useEffect(() => {
        if (!socket) return;
        const handleTapeChange = (data: { barcode?: string; message?: string } | undefined) => {
            const msg = data?.message || `Media change required${data?.barcode ? `: insert ${data.barcode}` : ''}`;
            setTapeChangeAlert({ barcode: data?.barcode, message: msg });
            showToast(msg, 'warning');
        };
        socket.on('tape_change_required', handleTapeChange);
        return () => {
            socket.off('tape_change_required', handleTapeChange);
        };
    }, [socket, showToast]);

    // Check system stats
    useEffect(() => {
        const fetchStats = async () => {
            if (isDemoMode) {
                setStats([
                    { label: 'UPTIME', value: '12D 4H 32M', icon: 'timer' },
                    { label: 'LOAD', value: '0.12 0.24 0.18', icon: 'analytics' },
                    { label: 'DRIVES', value: '1/2 BUSY', icon: 'settings_input_hdmi' },
                    { label: 'TAPES', value: '24', icon: 'hard_drive' },
                    { label: 'STORAGE', value: '450.2 TB', icon: 'database' },
                    { label: 'ACTIVE JOBS', value: '1', icon: 'sync' },
                    { label: 'MAINTENANCE', value: 'OPTIMAL', icon: 'cleaning_services' }
                ]);
                return;
            }

            try {
                const results = await Promise.allSettled([
                    api.getSystemInfo(),
                    api.getTapes(),
                    api.getJobs(),
                    api.getDriveHealth()
                ]);

                const [sysSettled, tapeSettled, jobSettled, driveSettled] = results;
                const sysRes: ApiResponse<SystemInfo> = sysSettled.status === 'fulfilled' ? sysSettled.value : { success: false };
                const tapeRes: ApiResponse<{ tapes: Tape[] }> = tapeSettled.status === 'fulfilled' ? tapeSettled.value : { success: false };
                const jobRes: ApiResponse<{ jobs: Job[]; counts?: { active: number; history: number; all: number } }> = jobSettled.status === 'fulfilled' ? jobSettled.value : { success: false };
                const driveRes: ApiResponse<{ drives: Drive[] }> = driveSettled.status === 'fulfilled' ? driveSettled.value : { success: false };

                const getUptime = () => {
                    if (!sysRes.success || sysRes.data?.uptime === undefined) return "---";
                    const upt = sysRes.data.uptime;
                    const days = Math.floor(upt / 86400);
                    const hours = Math.floor((upt % 86400) / 3600);
                    const mins = Math.floor((upt % 3600) / 60);
                    return `${days}D ${hours}H ${mins}M`;
                };

                const getLoad = () => {
                    if (!sysRes.success || !Array.isArray(sysRes.data?.load_avg)) return "---";
                    return sysRes.data.load_avg.map((l: number) => l.toFixed(2)).join(' ');
                };

                const getDrives = () => {
                    if (!driveRes.success || !driveRes.data?.drives) return "---";
                    const busy = driveRes.data.drives.filter((d) => d.status === 'busy').length;
                    return `${busy}/${driveRes.data.drives.length} BUSY`;
                };

                const nonPlaceholderTapes = tapeRes.success && Array.isArray(tapeRes.data?.tapes)
                    ? tapeRes.data.tapes.filter((t) => !isPlaceholderTape(t))
                    : null;

                const getStorage = () => {
                    if (!nonPlaceholderTapes) return "---";
                    const used = nonPlaceholderTapes
                        .filter((t) => !isCleaningTape(t))
                        .reduce((acc: number, t) => acc + (t.used_bytes || 0), 0);
                    return formatStorageBytes(used);
                };

                const isCleaningNeeded = driveRes.success && driveRes.data?.drives?.some((d) => d.cleaning_needed);

                const activeJobsCount = jobRes.success && jobRes.data?.counts
                    ? jobRes.data.counts.active
                    : (jobRes.success && Array.isArray(jobRes.data?.jobs)
                        ? jobRes.data.jobs.filter((j) => isActiveJobStatus(j.status)).length
                        : "---");

                const newStats = [
                    { label: 'UPTIME', value: getUptime(), icon: 'timer' },
                    { label: 'LOAD', value: getLoad(), icon: 'analytics' },
                    { label: 'DRIVES', value: getDrives(), icon: 'settings_input_hdmi' },
                    { label: 'TAPES', value: nonPlaceholderTapes ? nonPlaceholderTapes.length : "---", icon: 'hard_drive' },
                    { label: 'STORAGE', value: getStorage(), icon: 'database' },
                    { label: 'ACTIVE JOBS', value: activeJobsCount, icon: 'sync' },
                    {
                        label: 'MAINTENANCE',
                        value: isCleaningNeeded ? 'CLEANING REQ' : 'OPTIMAL',
                        icon: 'cleaning_services',
                        urgent: isCleaningNeeded
                    }
                ];

                setStats(newStats);
            } catch (err) {
                console.error("Failed to fetch ticker stats", err);
            }
        };

        const checkHealth = async () => {
            if (isDemoMode) {
                setSystemStatus('online');
                return;
            }
            try {
                const res = await api.getHealth();
                if (res.success && res.data) {
                    const status = res.data.status;
                    if (status === 'healthy') {
                        setSystemStatus('online');
                    } else if (status === 'degraded') {
                        setSystemStatus('warning');
                    } else {
                        setSystemStatus('offline');
                    }
                } else {
                    setSystemStatus('offline');
                }
            } catch {
                setSystemStatus('offline');
            }
        };

        checkHealth();
        fetchStats();
        const interval = setInterval(() => {
            checkHealth();
            fetchStats();
        }, 15000);
        return () => clearInterval(interval);
    }, [isDemoMode]);

    const handleLogout = async () => {
        await logout();
        localStorage.removeItem('csrfToken');
        navigate('/');
    };

    return (
        <div className="flex h-screen w-full bg-[#09090b] text-white overflow-hidden selection:bg-primary selection:text-black font-sans">
            {mobileMenuOpen && (
                <div
                    className="fixed inset-0 bg-black/60 z-30 md:hidden"
                    onClick={() => setMobileMenuOpen(false)}
                />
            )}

            {/* Sidebar (64px desktop rail, collapsible drawer on mobile) */}
            <aside
                aria-label="Primary Navigation"
                className={cn(
                    "fixed md:static inset-y-0 left-0 flex flex-col items-start md:items-center bg-[#121214] border-r border-[#27272a] py-4 gap-5 shrink-0 z-40 transition-transform duration-200 w-56 md:w-[64px]",
                    mobileMenuOpen ? "translate-x-0" : "-translate-x-full invisible md:visible md:translate-x-0"
                )}
            >
                {/* Logo Area */}
                <div className="w-full px-3 md:px-0 flex items-center justify-between md:justify-center mb-1">
                    <Link
                        to="/"
                        onClick={() => setMobileMenuOpen(false)}
                        aria-label="FossilSafe Dashboard"
                        className="size-10 flex items-center justify-center rounded bg-primary/10 border border-primary/20 shadow-[0_0_10px_rgba(25,230,100,0.1)] group cursor-pointer hover:bg-primary/20 transition-all duration-300 overflow-hidden"
                    >
                        <img src="/fossilsafe-logo.svg" alt="FossilSafe" className="size-10 object-contain" />
                    </Link>
                    <button
                        type="button"
                        aria-label="Close navigation menu"
                        onClick={() => setMobileMenuOpen(false)}
                        className="md:hidden p-1.5 text-[#a1a1aa] hover:text-white rounded"
                    >
                        <AppIcon name="close" className="text-lg" />
                    </button>
                </div>

                {/* Navigation */}
                <nav className="flex flex-col gap-1.5 w-full px-2 overflow-y-auto custom-scrollbar">
                    <NavLink to="/" icon="grid_view" label="Dashboard" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/jobs" icon="list_alt" label="Jobs" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/schedules" icon="calendar_month" label="Schedules" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/tapes" icon="hard_drive" label="Tapes" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/restore" icon="settings_backup_restore" label="Restore" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/recovery" icon="medical_services" label="Disaster Recovery" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/equipment" icon="inventory_2" label="Equipment" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/self-test" icon="content_paste_search" label="Self-Test" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/backup-sets" icon="account_tree" label="Backup Sets" onNavigate={() => setMobileMenuOpen(false)} />
                    <NavLink to="/settings" icon="settings" label="Settings" onNavigate={() => setMobileMenuOpen(false)} />
                    <button
                        type="button"
                        aria-label="Operator Manual"
                        onClick={() => { setMobileMenuOpen(false); setShowHelp(true); }}
                        className="h-10 w-full flex items-center justify-start md:justify-center gap-3 md:gap-0 px-3 md:px-0 rounded-md transition-all relative group text-muted-foreground hover:text-foreground hover:bg-white/5"
                    >
                        <AppIcon name="menu_book" className="text-[20px]" />
                        <span className="md:hidden text-xs font-semibold tracking-wide">Operator Manual</span>
                        <div className="hidden md:block absolute left-14 ml-2 px-2 py-1 bg-[#121214] border border-[#27272a] rounded text-[10px] uppercase font-bold text-white opacity-0 group-hover:opacity-100 transition-opacity pointer-events-none whitespace-nowrap z-50 shadow-xl">
                            MANUAL
                        </div>
                    </button>
                </nav>

                {/* User Menu */}
                <div className="mt-auto flex flex-col gap-4 items-center w-full px-2 relative">
                    <div className="h-px w-full bg-[#27272a]"></div>
                    <div className="relative w-full">
                        <button
                            type="button"
                            aria-label="Account menu"
                            aria-expanded={showUserMenu}
                            onClick={() => setShowUserMenu(!showUserMenu)}
                            className="h-10 w-full flex items-center justify-start md:justify-center gap-3 md:gap-0 px-3 md:px-0 rounded-md text-muted-foreground hover:text-white hover:bg-white/5 transition-colors"
                        >
                            <AppIcon name="account_circle" className="text-[20px]" />
                            <span className="md:hidden text-xs font-semibold tracking-wide">{user?.username || 'admin'}</span>
                        </button>

                        {/* User Dropdown Menu */}
                        {showUserMenu && (
                            <div className="absolute bottom-12 left-0 w-44 bg-[#121214] border border-[#27272a] rounded-md shadow-xl z-50 overflow-hidden">
                                <div className="px-3 py-2 border-b border-[#27272a] bg-[#18181b]/50">
                                    <span className="text-[10px] text-muted-foreground font-mono uppercase tracking-wider">Logged in as</span>
                                    <p className="text-xs font-bold text-white">{user?.username || 'admin'}</p>
                                </div>
                                <Link
                                    to="/settings?tab=Users"
                                    onClick={() => { setShowUserMenu(false); setMobileMenuOpen(false); }}
                                    className="flex items-center gap-2 px-3 py-2 text-xs text-muted-foreground hover:bg-white/5 hover:text-white transition-colors"
                                >
                                    <AppIcon name="settings" className="text-sm" />
                                    User Settings
                                </Link>
                                <button
                                    type="button"
                                    onClick={handleLogout}
                                    className="w-full flex items-center gap-2 px-3 py-2 text-xs text-destructive-text hover:bg-destructive/10 transition-colors"
                                >
                                    <AppIcon name="logout" className="text-sm" />
                                    Logout
                                </button>
                            </div>
                        )}
                    </div>
                </div>
            </aside>

            {/* Main Content Area */}
            <main className="flex-1 flex flex-col h-full overflow-hidden relative min-w-0">
                {/* Header */}
                <header className="h-16 border-b border-[#27272a] bg-[#09090b]/80 backdrop-blur-md flex items-center justify-between px-4 md:px-6 shrink-0 z-10 gap-3">
                    <div className="flex items-center gap-3 min-w-0">
                        <button
                            type="button"
                            aria-label="Open navigation menu"
                            aria-expanded={mobileMenuOpen}
                            onClick={() => setMobileMenuOpen(true)}
                            className="md:hidden p-2 -ml-1 rounded-md border border-[#27272a] bg-[#121214] text-[#e4e4e7] hover:text-white"
                        >
                            <AppIcon name="menu" className="text-lg" />
                        </button>
                        <h1 className="text-sm sm:text-lg md:text-xl font-bold tracking-[0.06em] sm:tracking-[0.1em] text-white uppercase antialiased whitespace-nowrap">
                            FossilSafe
                        </h1>
                    </div>

                    <div className="flex items-center gap-4 shrink-0">
                        {/* Status Pill - Dynamic based on actual system health */}
                        <div className={cn("flex items-center gap-1.5 sm:gap-2 px-2.5 sm:px-3 py-1 sm:py-1.5 rounded-full border shrink-0", getStatusConfig(systemStatus).bgClass)}>
                            <div className={cn("size-2 rounded-full animate-pulse", getStatusConfig(systemStatus).dotClass)}></div>
                            <span className={cn("text-[10px] font-bold tracking-widest uppercase text-white shadow-sm", getStatusConfig(systemStatus).textClass)}>{getStatusConfig(systemStatus).label}</span>
                        </div>
                    </div>
                </header>

                {/* Dashboard/Page Content */}
                <div className="flex-1 overflow-y-auto p-4 md:p-6 scroll-smooth custom-scrollbar">
                    {tapeChangeAlert && (
                        <div role="alert" className="mb-4 p-3 rounded border border-amber-500/40 bg-amber-500/10 flex items-center justify-between gap-4">
                            <span className="text-xs text-amber-200 font-medium">{tapeChangeAlert.message}</span>
                            <div className="flex items-center gap-2 shrink-0">
                                <button
                                    type="button"
                                    onClick={() => { setTapeChangeAlert(null); navigate('/restore'); }}
                                    className="px-2.5 py-1 rounded bg-amber-500/20 text-amber-200 text-[10px] font-bold uppercase tracking-wider hover:bg-amber-500/30"
                                >
                                    Inspect Restore
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setTapeChangeAlert(null)}
                                    className="px-2 py-1 text-amber-200/80 hover:text-white text-[10px] font-bold uppercase"
                                >
                                    Dismiss
                                </button>
                            </div>
                        </div>
                    )}
                    <Outlet />
                </div>

                <footer className="h-8 flex shrink-0 items-center justify-between border-t border-[#27272a] bg-[#0c0c0e] px-3 md:px-6 gap-3">
                    <div className="flex items-center gap-4 text-[11px] font-mono uppercase tracking-[0.2em] shrink-0">
                        <a href="https://fossilsafe.io" target="_blank" rel="noopener noreferrer" className="text-muted-foreground hover:text-primary transition-colors font-bold">
                            fossilsafe.io
                        </a>
                    </div>

                    <div className="hidden sm:flex flex-1 max-w-[800px] h-full min-w-0 items-center gap-2">
                        <SystemTicker stats={stats} paused={tickerPaused} />
                        <button
                            type="button"
                            onClick={() => setTickerPaused((prev) => !prev)}
                            aria-label={tickerPaused ? "Resume system ticker" : "Pause system ticker"}
                            className="shrink-0 px-2 py-0.5 rounded border border-[#27272a] text-[10px] font-mono uppercase text-[#a1a1aa] hover:text-white flex items-center gap-1"
                        >
                            <AppIcon name={tickerPaused ? "play_arrow" : "pause"} className="text-[11px]" />
                            <span>{tickerPaused ? "Play" : "Pause"}</span>
                        </button>
                    </div>

                    <div className="hidden lg:flex w-16 justify-end shrink-0">
                    </div>
                </footer>
            </main>

            {/* Click outside to close user menu */}
            {showUserMenu && (
                <div
                    className="fixed inset-0 z-10"
                    onClick={() => setShowUserMenu(false)}
                />
            )}
            <HelpSystem
                isOpen={showHelp}
                onClose={() => setShowHelp(false)}
            />
        </div>
    )
}
