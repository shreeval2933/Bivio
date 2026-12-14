import { Server as SocketIOServer, Socket } from 'socket.io';
import jwt from 'jsonwebtoken';
import { z } from 'zod';
import { env } from '../config/env';
import { prisma } from '../shared/prisma';
import { messagingService } from '../modules/messaging/messaging.service';
import { sendMessageSchema } from '../modules/messaging/messaging.schema';
import { AppError, ForbiddenError } from '../shared/errors';

/**
 * Extracted from server.ts so that file stays pure bootstrap (create the
 * HTTP server, wire the port, wire shutdown) rather than growing every time
 * a new socket concern is added. Each socket "area" gets its own file here
 * (chatSocket.ts today; a future presence.ts would sit alongside it), and
 * index.ts is the single entry point server.ts calls.
 *
 * Every payload comes from the client, so it is validated with the same
 * schema the REST route uses, and every handler catches its own errors: an
 * unhandled rejection in a socket handler would take the whole API down.
 */

/** Room a user's sockets join on connect; notifications are pushed to it. */
export const userRoom = (userId: string) => `user:${userId}`;
export const chatRoom = (roomId: string) => `room:${roomId}`;

const roomIdSchema = z.string().uuid();
const socketSendSchema = sendMessageSchema.extend({ roomId: roomIdSchema });

type Ack = (res: { ok: true; id?: string } | { ok: false; code: string; message?: string }) => void;

/** Wraps a handler: never rejects, replies through the ack callback if the client sent one. */
function handle<T>(socket: Socket, event: string, fn: (payload: T) => Promise<{ id?: string } | void>) {
  socket.on(event, async (payload: T, ack?: Ack) => {
    const reply = typeof ack === 'function' ? ack : undefined;
    try {
      const out = await fn(payload);
      reply?.({ ok: true, ...(out ?? {}) });
    } catch (err) {
      // Only our own errors carry a message meant for users; anything else
      // (e.g. a database error) is logged and reported generically.
      let code = 'FAILED', message = 'Something went wrong';
      if (err instanceof z.ZodError) { code = 'BAD_REQUEST'; message = 'Invalid payload'; }
      else if (err instanceof AppError) { code = err.code; message = err.message; }
      else console.error(`[socket] ${event} failed:`, err);
      if (reply) reply({ ok: false, code, message });
      else socket.emit('error', { code, message, event });
    }
  });
}

export function registerChatSocket(io: SocketIOServer): void {
  // Auth middleware for the socket handshake — mirrors the HTTP authenticate
  // middleware but for the WebSocket upgrade path.
  io.use((socket, next) => {
    try {
      const token = socket.handshake.auth?.token;
      if (typeof token !== 'string' || !token) return next(new Error('UNAUTHORIZED'));
      const payload = jwt.verify(token, env.JWT_SECRET) as { sub?: string; role?: string };
      if (typeof payload.sub !== 'string') return next(new Error('UNAUTHORIZED'));
      socket.data.userId = payload.sub;
      next();
    } catch {
      next(new Error('UNAUTHORIZED'));
    }
  });

  io.on('connection', (socket) => {
    socket.join(userRoom(socket.data.userId));

    handle<string>(socket, 'room:join', async (raw) => {
      const roomId = roomIdSchema.parse(raw);
      // Re-check membership on every join — a client can emit any event with
      // any payload, never trust the room id alone.
      const member = await prisma.chatParticipant.findFirst({
        where: { roomId, userId: socket.data.userId },
        select: { id: true },
      });
      if (!member) throw new ForbiddenError('Not a member of this room');
      await socket.join(chatRoom(roomId));
    });

    handle<string>(socket, 'room:leave', async (raw) => {
      await socket.leave(chatRoom(roomIdSchema.parse(raw)));
    });

    handle<unknown>(socket, 'message:send', async (raw) => {
      const { roomId, body, attachmentUrls } = socketSendSchema.parse(raw);
      // Same service method as the REST route: persistence, membership and
      // lock checks never diverge. It persists BEFORE anything is broadcast;
      // the broadcast itself is the MessageSent listener in index.ts, so
      // REST-sent messages reach connected sockets too.
      const message = await messagingService.sendMessage(socket.data.userId, roomId, { body, attachmentUrls });
      return { id: message.id };
    });
  });
}
