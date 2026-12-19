import type { SocketTicketResponse } from "@/__generated__";
import api from "@/services/api";

type SocketAuthPayload = { ticket?: string };

const TICKET_ATTEMPTS = 2;

/** Fetches a single-use ticket for one handshake, since sockets ignore the session cookie. */
export async function fetchSocketAuth(): Promise<SocketAuthPayload> {
  // The API client refreshes a stale CSRF token before rejecting, so a retry passes.
  for (let attempt = 1; attempt <= TICKET_ATTEMPTS; attempt++) {
    try {
      const { data } = await api.post<SocketTicketResponse>(
        "/auth/socket-ticket",
      );
      return data.ticket ? { ticket: data.ticket } : {};
    } catch {
      // Out of attempts, the socket connects anonymously and joins no rooms.
    }
  }
  return {};
}

/** Socket.IO `auth` option that fetches a fresh ticket on every connect and reconnect. */
export function socketAuth(cb: (payload: SocketAuthPayload) => void): void {
  void fetchSocketAuth().then(cb);
}
