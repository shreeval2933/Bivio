import { io, Socket } from 'socket.io-client';

let socket: Socket | null = null;
let socketUserId: string | null = null;

/** The user id (JWT "sub") a token belongs to. Read only, never trusted: the server verifies it. */
const userIdOf = (token?: string): string | null => {
  try {
    const part = token?.split('.')[1];
    if (!part) return null;
    const json = atob(part.replace(/-/g, '+').replace(/_/g, '/'));
    return (JSON.parse(json) as { sub?: string }).sub ?? null;
  } catch {
    return null;
  }
};

/**
 * One socket per browser tab. The handshake authenticates it once, so when a
 * different user signs in the old connection is closed rather than reused:
 * otherwise the new user would keep receiving the previous user's events.
 * A refreshed token for the same user only updates the credentials used on
 * the next reconnect.
 */
export const getSocket = (token?: string): Socket => {
  const userId = userIdOf(token);
  if (socket && token && userId !== socketUserId) {
    disconnectSocket();
  }
  if (!socket) {
    const socketUrl = process.env.NEXT_PUBLIC_SOCKET_URL || 'http://localhost:4000';
    socket = io(socketUrl, { autoConnect: false, auth: { token } });
    socketUserId = userId;
  } else if (token) {
    socket.auth = { token };
  }
  return socket;
};

/** Call on sign-out. */
export const disconnectSocket = (): void => {
  if (socket) {
    socket.removeAllListeners();
    socket.disconnect();
  }
  socket = null;
  socketUserId = null;
};
