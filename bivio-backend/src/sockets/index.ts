import { Server as SocketIOServer } from 'socket.io';
import { events } from '../shared/events';
import { prisma } from '../shared/prisma';
import { registerChatSocket, chatRoom, userRoom } from './chatSocket';

/**
 * Single entry point server.ts calls. Registers every socket "area" and
 * wires domain events to their broadcasts — this file (plus chatSocket.ts)
 * is the only place in the codebase that knows Socket.IO exists. Modules
 * like messaging never import socket.io directly; they emit a typed domain
 * event and this file decides what to do with it.
 */
export function registerSockets(io: SocketIOServer): void {
  registerChatSocket(io);

  // The messaging module emits this after persisting a message, regardless
  // of whether it arrived via REST or a socket handler.
  // Delivered to every participant's personal room (joined on connect), so
  // it survives reconnects and also updates unread counts for rooms the user
  // isn't looking at. Socket.IO sends one copy per socket across the rooms.
  events.on('MessageSent', ({ roomId, message }) => {
    prisma.chatParticipant
      .findMany({ where: { roomId }, select: { userId: true } })
      .then((ps) => io.to([chatRoom(roomId), ...ps.map((p) => userRoom(p.userId))]).emit('message:new', message))
      .catch((err) => console.error('[socket] message:new broadcast failed:', err));
  });

  // Only a nudge: the client refetches through the authenticated REST API,
  // so nothing about the notification itself travels over the socket.
  events.on('NotificationsCreated', ({ userIds }) => {
    for (const id of userIds) io.to(userRoom(id)).emit('notification:new');
  });
}
