import React, { useEffect, useState, ReactNode } from 'react';
import { io, Socket } from 'socket.io-client';
import { useAuth } from './authStore';
import { SocketContext } from './socketStore';

interface SocketProviderProps {
    children: ReactNode;
}

interface AuthPingResponse {
    ok?: boolean;
}

export const SocketProvider: React.FC<SocketProviderProps> = ({ children }) => {
    const { token } = useAuth();
    const [socketEntry, setSocketEntry] = useState<{ token: string; socket: Socket } | null>(null);
    const [isConnected, setIsConnected] = useState(false);

    useEffect(() => {
        if (!token) {
            return;
        }

        let cancelled = false;
        // In production, Nginx proxies /socket.io/ on the same origin.
        // Include polling fallback for Gunicorn gthread deployments and send the token during handshake.
        const socketInstance = io({
            path: '/socket.io/',
            transports: ['polling', 'websocket'],
            auth: { token },
            autoConnect: true,
            reconnectionAttempts: 5,
        });

        socketInstance.on('connect', () => {
            socketInstance.emit('auth_ping', { token }, (response: AuthPingResponse | undefined) => {
                if (!cancelled) {
                    setIsConnected(Boolean(response?.ok));
                }
            });
        });

        socketInstance.on('disconnect', () => {
            if (!cancelled) {
                setIsConnected(false);
            }
        });

        socketInstance.on('connect_error', () => {
            if (!cancelled) {
                setIsConnected(false);
            }
        });

        queueMicrotask(() => {
            if (!cancelled) {
                setSocketEntry({ token, socket: socketInstance });
            }
        });

        return () => {
            cancelled = true;
            socketInstance.disconnect();
            setIsConnected(false);
        };
    }, [token]);

    const activeSocket = token && socketEntry?.token === token ? socketEntry.socket : null;

    return (
        <SocketContext.Provider value={{ socket: activeSocket, isConnected: Boolean(activeSocket) && isConnected }}>
            {children}
        </SocketContext.Provider>
    );
};
