import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AppLayout from '@/layouts/AppLayout';
import HelpSystem from '@/components/HelpSystem';
import CreateJobWizard from '@/components/CreateJobWizard';
import CreateScheduleModal from '@/components/schedules/CreateScheduleModal';
import EditScheduleModal from '@/components/schedules/EditScheduleModal';
import { api } from '@/lib/api';

vi.mock('@/lib/demoModeData', () => ({
    useDemoMode: () => ({ isDemoMode: false, toggleDemoMode: vi.fn() }),
}));

vi.mock('@/contexts/authStore', () => ({
    useAuth: () => ({
        user: { id: 1, username: 'admin', role: 'admin' },
        logout: vi.fn(),
        token: 'test-token',
    }),
}));

vi.mock('@/contexts/socketStore', () => ({
    useSocket: () => ({ socket: null, connected: false }),
}));

vi.mock('@/contexts/toastStore', () => ({
    useToast: () => ({ showToast: vi.fn(), toasts: [], removeToast: vi.fn() }),
}));

describe('Sidebar overflow fix, Operator Manual, and Archive copy closure', () => {
    beforeEach(() => {
        vi.restoreAllMocks();
        vi.spyOn(api, 'getHealth').mockResolvedValue({ success: true, data: { status: 'healthy', version: '1.0.0' } });
        vi.spyOn(api, 'getSystemInfo').mockResolvedValue({ success: false });
        vi.spyOn(api, 'getTapes').mockResolvedValue({ success: true, data: { tapes: [] } });
        vi.spyOn(api, 'getJobs').mockResolvedValue({ success: true, data: { jobs: [] } });
        vi.spyOn(api, 'getDriveHealth').mockResolvedValue({ success: true, data: { drives: [] } });
        vi.spyOn(api, 'getSources').mockResolvedValue({
            success: true,
            data: {
                sources: [{ id: 1, name: 'Finance NAS', type: 'smb', source_type: 'smb', smb_path: '//nas/finance' }],
            },
        } as unknown as Awaited<ReturnType<typeof api.getSources>>);
        vi.spyOn(api, 'getHooks').mockResolvedValue({
            success: true,
            data: { pre: [], post: [] },
        } as unknown as Awaited<ReturnType<typeof api.getHooks>>);
    });

    it('AppLayout renders portal tooltips on hover and focus without inline nav overflow tooltips and opens contextual help', () => {
        const { container } = render(
            <MemoryRouter initialEntries={['/tapes']}>
                <AppLayout />
            </MemoryRouter>
        );

        const nav = container.querySelector('aside[aria-label="Primary Navigation"] nav');
        expect(nav).not.toBeNull();
        expect(nav?.innerHTML).not.toContain('left-14');

        const manualBtn = screen.getByRole('button', { name: 'Operator Manual' });
        fireEvent.mouseEnter(manualBtn);
        const hoverTip = screen.getByRole('tooltip');
        expect(hoverTip).toHaveTextContent('Operator Manual');
        expect(manualBtn).toHaveAttribute('aria-describedby', hoverTip.id);

        fireEvent.mouseLeave(manualBtn);
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

        const schedulesLink = screen.getByRole('link', { name: 'Schedules' });
        fireEvent.focus(schedulesLink);
        const focusTip = screen.getByRole('tooltip');
        expect(focusTip).toHaveTextContent('Schedules');
        expect(schedulesLink).toHaveAttribute('aria-describedby', focusTip.id);

        fireEvent.keyDown(window, { key: 'Escape' });
        expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

        const contextualBtn = screen.getByRole('button', { name: 'Open contextual operator manual' });
        fireEvent.click(contextualBtn);

        const dialog = screen.getByRole('dialog');
        expect(dialog).toBeInTheDocument();
        expect(screen.getByText(/Route context:/i)).toBeInTheDocument();
        expect(dialog).toHaveTextContent('Tape Inventory, Scanning, Formatting, Wiping & LTFS');
    });

    it('HelpSystem supports live search, section scroll reset, cross-reference navigation, and Escape close', () => {
        const onClose = vi.fn();
        render(<HelpSystem isOpen={true} onClose={onClose} initialSection="tapes" currentRoute="/tapes" />);

        const scrollContainer = screen.getByTestId('manual-content-scroll');
        scrollContainer.scrollTop = 180;

        // Cross-reference or sidebar click resets scrollTop = 0
        fireEvent.click(screen.getByRole('button', { name: 'Schedules' }));
        expect(scrollContainer.scrollTop).toBe(0);
        expect(screen.getByRole('dialog')).toHaveTextContent('Automated Scheduling & 6-Field UTC Cron');

        // Navigate back to Tape Inventory unfiltered to inspect accurate labels & formatting
        fireEvent.click(screen.getAllByRole('button', { name: /Tape Inventory/i })[0]);
        const dialog = screen.getByRole('dialog');
        expect(dialog).not.toHaveTextContent('System Installation & Prerequisites');
        expect(dialog).not.toHaveTextContent('Currently Defective');
        // Working features must not render blanket Implemented badges or global status legends
        expect(dialog).not.toHaveTextContent('Implemented');
        expect(dialog).toHaveTextContent('Scan Library');
        expect(dialog).toHaveTextContent('Bulk Actions Bar');
        expect(dialog.querySelectorAll('code').length).toBeGreaterThan(0);
        const visibleNonPreText = Array.from(dialog.querySelectorAll('p, li, td, h4, strong, div'))
            .filter((el) => !el.closest('pre'))
            .map((el) => el.textContent || '')
            .join(' ');
        expect(visibleNonPreText).not.toContain('`');
        expect(visibleNonPreText).not.toContain('**');
        expect(dialog).toHaveTextContent(/Admin required for both single.*and bulk.*operations/i);

        // Live search filters down sections to matching entries (`rewind` / `weof` quick erase)
        const searchInput = screen.getByLabelText('Search operator manual');
        fireEvent.change(searchInput, { target: { value: 'weof' } });
        expect(screen.getByText(/1 matching section/i)).toBeInTheDocument();
        expect(dialog).toHaveTextContent('mt weof');

        fireEvent.keyDown(document, { key: 'Escape' });
        expect(onClose).toHaveBeenCalledTimes(1);
    });

    it('CreateJobWizard, CreateScheduleModal, and EditScheduleModal present non-destructive Archive retention copy cleanly', async () => {
        render(
            <MemoryRouter>
                <CreateJobWizard isOpen={true} onClose={vi.fn()} tapes={[]} />
            </MemoryRouter>
        );
        expect(screen.getByText('Source Retained')).toBeInTheDocument();
        expect(screen.queryByText('Destructive')).not.toBeInTheDocument();

        render(
            <MemoryRouter>
                <CreateScheduleModal isOpen={true} onClose={vi.fn()} onSuccess={vi.fn()} />
            </MemoryRouter>
        );
        fireEvent.change(screen.getByLabelText(/Schedule Name/i), { target: { value: 'Archive Sched' } });
        fireEvent.change(await screen.findByLabelText(/Source \(SMB Supported\)/i), { target: { value: '1' } });
        fireEvent.change(screen.getByLabelText(/Job Type/i), { target: { value: 'archive' } });
        expect(screen.getByText(/Archive Policy & Fail-Closed Retention/i)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /^Create Schedule$/i })).toBeDisabled();
        expect(screen.queryByText(/Confirm source file deletion/i)).not.toBeInTheDocument();

        render(
            <MemoryRouter>
                <EditScheduleModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onSuccess={vi.fn()}
                    schedule={{
                        id: 5,
                        name: 'Existing Archive',
                        cron: '0 0 2 * * *',
                        job_type: 'archive',
                        backup_mode: 'full',
                        source_id: 1,
                        compression: 'zstd',
                    }}
                />
            </MemoryRouter>
        );
        // Switching to archive requires explicit confirmation without misleading deletion copy
        const jobTypeSelects = await screen.findAllByLabelText(/Job Type/i);
        fireEvent.change(jobTypeSelects[jobTypeSelects.length - 1], { target: { value: 'backup' } });
        fireEvent.change(jobTypeSelects[jobTypeSelects.length - 1], { target: { value: 'archive' } });
        expect(screen.getByRole('button', { name: /Save Changes/i })).toBeDisabled();
    });
});
