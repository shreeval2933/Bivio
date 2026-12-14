'use client';

import { useEffect, useState } from 'react';
import type { Socket } from 'socket.io-client';
import { useAppSelector } from './useAppSelector';
import { useAppDispatch } from './useAppDispatch';
import { disconnectSocket, getSocket } from '@/lib/socket';
import { notificationsApi } from '@/store/api/notificationsApi';

const socketsEnabled = process.env.NEXT_PUBLIC_USE_MOCKS === 'false';

/**
 * Connects the shared socket while signed in and, optionally, subscribes to
 * one event for the lifetime of the component. Signing out disconnects it.
 * No-ops while NEXT_PUBLIC_USE_MOCKS is on: there is no server to connect to.
 */
export const useSocket = (
  eventName?: string,
  handler?: (...args: unknown[]) => void,
): Socket | null => {
  const token = useAppSelector((state) => state.auth.accessToken);

  useEffect(() => {
    if (!socketsEnabled) return;
    if (!token) {
      disconnectSocket();
      return;
    }

    const socket = getSocket(token);
    if (!socket.connected) socket.connect();

    if (eventName && handler) socket.on(eventName, handler);

    return () => {
      if (eventName && handler) socket.off(eventName, handler);
    };
  }, [token, eventName, handler]);

  return socketsEnabled && token ? getSocket(token) : null;
};

/** Whether the socket is connected right now; pages poll slowly while it is. */
export const useSocketConnected = (socket: Socket | null): boolean => {
  const [connected, setConnected] = useState(!!socket?.connected);
  useEffect(() => {
    if (!socket) return setConnected(false);
    const up = () => setConnected(true);
    const down = () => setConnected(false);
    setConnected(socket.connected);
    socket.on('connect', up);
    socket.on('disconnect', down);
    return () => {
      socket.off('connect', up);
      socket.off('disconnect', down);
    };
  }, [socket]);
  return connected;
};

/**
 * Refreshes the notification bell the moment the server stores one for this
 * user. Returns whether that live channel is up (callers fall back to polling).
 */
export const useRealtimeNotifications = (): boolean => {
  const dispatch = useAppDispatch();
  const socket = useSocket();
  const connected = useSocketConnected(socket);

  useEffect(() => {
    if (!socket) return;
    const refresh = () => dispatch(notificationsApi.util.invalidateTags([{ type: 'Notification', id: 'LIST' }]));
    socket.on('notification:new', refresh);
    // Anything that arrived while disconnected
    socket.on('connect', refresh);
    return () => {
      socket.off('notification:new', refresh);
      socket.off('connect', refresh);
    };
  }, [socket, dispatch]);

  return connected;
};
