import { useState, useRef, useCallback, useMemo, useEffect, ReactNode } from 'react';
import { cn } from '@/lib/utils';
import { AppIcon } from '@/components/ui/AppIcon';
import { ToastContext, Toast, ToastType } from './toastStore';

export const ToastProvider = ({ children }: { children: ReactNode }) => {
    const [toasts, setToasts] = useState<Toast[]>([]);
    const nextIdRef = useRef(0);
    const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());

    useEffect(() => {
        const timers = timersRef.current;
        return () => {
            timers.forEach((timer) => clearTimeout(timer));
            timers.clear();
        };
    }, []);

    const removeToast = useCallback((id: string) => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
    }, []);

    const showToast = useCallback((message: string, type: ToastType = 'info') => {
        nextIdRef.current += 1;
        const id = `toast-${nextIdRef.current}`;
        setToasts((prev) => [...prev, { id, message, type }]);
        const timer = setTimeout(() => {
            timersRef.current.delete(timer);
            removeToast(id);
        }, 5000);
        timersRef.current.add(timer);
    }, [removeToast]);

    const contextValue = useMemo(
        () => ({ toasts, showToast, removeToast }),
        [toasts, showToast, removeToast]
    );

    return (
        <ToastContext.Provider value={contextValue}>
            {children}
            <div className="fixed bottom-4 right-4 z-[200] flex flex-col gap-2 pointer-events-none" aria-live="polite" aria-atomic="true">
                {toasts.map((toast) => (
                    <div
                        key={toast.id}
                        role={toast.type === 'error' || toast.type === 'warning' ? 'alert' : 'status'}
                        className={cn(
                            "px-4 py-3 rounded shadow-lg text-sm font-bold flex items-center gap-2 min-w-[300px] animate-in slide-in-from-right fade-in duration-300 pointer-events-auto",
                            toast.type === 'success' ? "bg-[#18181b] border border-primary/30 text-white" :
                                toast.type === 'warning' ? "bg-[#18181b] border border-amber-500/40 text-amber-200" :
                                    toast.type === 'error' ? "bg-[#18181b] border border-destructive/40 text-destructive-text" :
                                        "bg-[#18181b] border border-white/10 text-white"
                        )}
                    >
                        {toast.type === 'success' && <AppIcon name="check_circle" className="text-primary text-sm" />}
                        {toast.type === 'error' && <AppIcon name="error" className="text-destructive-text text-sm" />}
                        {toast.type === 'warning' && <AppIcon name="warning" className="text-amber-400 text-sm" />}
                        {toast.type === 'info' && <AppIcon name="info" className="text-blue-400 text-sm" />}
                        <span className="font-mono tracking-tight">{toast.message}</span>
                    </div>
                ))}
            </div>
        </ToastContext.Provider>
    );
};
