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
    const { token, user, isAuthenticated } = useAuth();
    const [socketEntry, setSocketEntry] = useState<{ sessionKey: string; socket: Socket } | null>(null);
    const [isConnected, setIsConnected] = useState(false);

    const sessionKey = isAuthenticated && user
        ? (token ? `token:${token}` : `cookie:${user.id}`)
        : null;

    useEffect(() => {
        if (!sessionKey) {
            return;
        }

        let cancelled = false;
        // In production, Nginx proxies /socket.io/ on the same origin.
        // Send credentials for cookie-only SSO sessions and optional Bearer token when present.
        const socketInstance = io({
            path: '/socket.io/',
            transports: ['polling', 'websocket'],
            withCredentials: true,
            ...(token ? { auth: { token } } : {}),
            autoConnect: true,
            reconnectionAttempts: 5,
        });

        socketInstance.on('connect', () => {
            socketInstance.emit('auth_ping', token ? { token } : {}, (response: AuthPingResponse | undefined) => {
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
                setSocketEntry({ sessionKey, socket: socketInstance });
            }
        });

        return () => {
            cancelled = true;
            socketInstance.disconnect();
            setIsConnected(false);
        };
    }, [sessionKey, token]);

    const activeSocket = sessionKey && socketEntry?.sessionKey === sessionKey ? socketEntry.socket : null;

    return (
        <SocketContext.Provider value={{ socket: activeSocket, isConnected: Boolean(activeSocket) && isConnected }}>
            {children}
        </SocketContext.Provider>
    );
};
