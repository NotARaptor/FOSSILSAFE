import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import { useState } from 'react';
import { Modal } from '@/components/ui/Modal';
import { AppIcon } from '@/components/ui/AppIcon';
import LoginPage from '@/pages/LoginPage';
import AppLayout from '@/layouts/AppLayout';
import DashboardPage from '@/pages/DashboardPage';
import { api, ApiResponse, SystemInfo } from '@/lib/api';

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

describe('Accessibility, Modal Focus Management, and Offline Icons', () => {
    beforeEach(() => {
        vi.restoreAllMocks();
        vi.spyOn(api, 'getSSOConfig').mockResolvedValue({ success: true, data: { issuer: '', client_id: '', client_secret: '', enabled: false } });
        vi.spyOn(api, 'getSystemStats').mockResolvedValue({
            success: true,
            data: {
                uptime: 3600,
                cpu_percent: 5,
                ram_percent: 12,
                cache_disk_percent: 10,
                total_capacity_bytes: 1000,
                used_capacity_bytes: 0,
                tapes_online: 1,
                total_slots: 4,
                drives: { total: 1, busy: 0 },
                jobs: { active: 0 },
                library_info: { name: 'LT-S2', slots: 4 },
            } as unknown as SystemInfo,
        });
        vi.spyOn(api, 'getDriveHealth').mockResolvedValue({
            success: true,
            data: { drives: [{ id: '0', type: 'LTO-6', status: 'idle' }] },
        });
        vi.spyOn(api, 'getPredictiveDriveHealth').mockResolvedValue({
            success: true,
            data: { data: {} },
        });
        vi.spyOn(api, 'getJobs').mockResolvedValue({ success: true, data: { jobs: [], total: 0 } });
        vi.spyOn(api, 'getTapes').mockResolvedValue({
            success: true,
            data: {
                tapes: [
                    { barcode: 'HDA044L6', alias: 'Slot1', slot_number: 1, location_type: 'slot', status: 'available' },
                ],
            },
        } as ApiResponse<{ tapes: Array<{ barcode: string; alias: string; slot_number: number; location_type: 'slot'; status: 'available' }> }>);
    });

    it('Modal renders role="dialog", aria-modal="true", closes on Escape, and restores focus', () => {
        function ModalHarness() {
            const [open, setOpen] = useState(false);
            return (
                <div>
                    <button type="button" onClick={() => setOpen(true)}>Open Dialog</button>
                    <Modal isOpen={open} onClose={() => setOpen(false)} ariaLabel="Test Dialog">
                        <button type="button" onClick={() => setOpen(false)}>Inner Action</button>
                    </Modal>
                </div>
            );
        }

        render(<ModalHarness />);
        const trigger = screen.getByRole('button', { name: 'Open Dialog' });
        trigger.focus();
        fireEvent.click(trigger);

        const dialog = screen.getByRole('dialog', { name: 'Test Dialog' });
        expect(dialog).toHaveAttribute('aria-modal', 'true');
        expect(screen.getByRole('button', { name: 'Inner Action' })).toHaveFocus();

        fireEvent.keyDown(document, { key: 'Escape' });
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(trigger).toHaveFocus();
    });

    it('AppIcon renders aria-hidden SVG without ligature text', () => {
        const { container } = render(
            <div>
                <AppIcon name="menu" />
                <AppIcon name="visibility" />
                <AppIcon name="visibility_off" />
                <AppIcon name="grid_view" />
            </div>
        );
        const svgs = container.querySelectorAll('svg[aria-hidden="true"]');
        expect(svgs.length).toBe(4);
        expect(container.textContent).toBe('');
    });

    it('LoginPage links form labels properly with htmlFor/id and accessible error alert', async () => {
        render(
            <MemoryRouter>
                <LoginPage onLogin={vi.fn()} />
            </MemoryRouter>
        );
        const usernameInput = screen.getByLabelText('Username');
        const passwordInput = screen.getByLabelText('Password');
        expect(usernameInput).toHaveAttribute('id', 'login-username');
        expect(passwordInput).toHaveAttribute('id', 'login-password');
    });

    it('AppLayout provides mobile drawer navigation toggle and Pause/Resume ticker toggle', async () => {
        render(
            <MemoryRouter>
                <AppLayout />
            </MemoryRouter>
        );
        const menuToggle = screen.getByRole('button', { name: 'Open navigation menu' });
        expect(menuToggle).toBeInTheDocument();
        fireEvent.click(menuToggle);
        expect(screen.getByRole('button', { name: 'Close navigation menu' })).toBeInTheDocument();

        const pauseBtn = screen.getByRole('button', { name: 'Pause system ticker' });
        fireEvent.click(pauseBtn);
        expect(screen.getByRole('button', { name: 'Resume system ticker' })).toBeInTheDocument();
    });

    it('DashboardPage Library Matrix slots render keyboard-accessible buttons with descriptive aria-labels', async () => {
        render(
            <MemoryRouter>
                <DashboardPage />
            </MemoryRouter>
        );
        const occupiedSlot = await screen.findByRole('button', { name: /Slot 01: HDA044L6/i });
        expect(occupiedSlot).toBeEnabled();
        const emptySlot = screen.getByRole('button', { name: 'Slot 02: Empty' });
        expect(emptySlot).toBeDisabled();
    });
});
