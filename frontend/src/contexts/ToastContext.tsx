import { createContext, useContext, useState, ReactNode } from 'react';
import { cn } from '@/lib/utils';
import { AppIcon } from '@/components/ui/AppIcon';

type ToastType = 'success' | 'error' | 'warning' | 'info';

interface Toast {
    id: string;
    message: string;
    type: ToastType;
}

interface ToastContextType {
    toasts: Toast[];
    showToast: (message: string, type: ToastType) => void;
    removeToast: (id: string) => void;
}

const ToastContext = createContext<ToastContextType | undefined>(undefined);

export const ToastProvider = ({ children }: { children: ReactNode }) => {
    const [toasts, setToasts] = useState<Toast[]>([]);

    const showToast = (message: string, type: ToastType = 'info') => {
        const id = Math.random().toString(36).substring(2, 9);
        setToasts((prev) => [...prev, { id, message, type }]);
        setTimeout(() => removeToast(id), 5000);
    };

    const removeToast = (id: string) => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
    };

    return (
        <ToastContext.Provider value={{ toasts, showToast, removeToast }}>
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

export const useToast = () => {
    const context = useContext(ToastContext);
    if (!context) {
        throw new Error('useToast must be used within a ToastProvider');
    }
    return context;
};
