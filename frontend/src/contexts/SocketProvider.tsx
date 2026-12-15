import React, { createContext, useContext, useEffect, useState, ReactNode } from 'react';
import { io, Socket } from 'socket.io-client';
import { useAuth } from './AuthContext';

interface SocketContextType {
    socket: Socket | null;
    isConnected: boolean;
}

const SocketContext = createContext<SocketContextType>({
    socket: null,
    isConnected: false,
});

export const useSocket = () => useContext(SocketContext);

interface SocketProviderProps {
    children: ReactNode;
}

export const SocketProvider: React.FC<SocketProviderProps> = ({ children }) => {
    const { token } = useAuth();
    const [socket, setSocket] = useState<Socket | null>(null);
    const [isConnected, setIsConnected] = useState(false);

    useEffect(() => {
        if (!token) {
            setSocket(null);
            setIsConnected(false);
            return;
        }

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
            socketInstance.emit('auth_ping', { token }, (response: any) => {
                if (response?.ok) {
                    setIsConnected(true);
                } else {
                    setIsConnected(false);
                }
            });
        });

        socketInstance.on('disconnect', () => {
            setIsConnected(false);
        });

        socketInstance.on('connect_error', () => {
            setIsConnected(false);
        });

        setSocket(socketInstance);

        return () => {
            socketInstance.disconnect();
        };
    }, [token]);

    return (
        <SocketContext.Provider value={{ socket, isConnected }}>
            {children}
        </SocketContext.Provider>
    );
};
