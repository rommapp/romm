import type { SocketTicketResponse } from "@/__generated__";
import api from "@/services/api";

type SocketAuthPayload = { ticket?: string };

/** Fetches a single-use ticket for one handshake, since sockets ignore the session cookie. */
export async function fetchSocketAuth(): Promise<SocketAuthPayload> {
  try {
    const { data } = await api.post<SocketTicketResponse>(
      "/auth/socket-ticket",
    );
    return data.ticket ? { ticket: data.ticket } : {};
  } catch {
    // An anonymous socket still connects; it just joins no rooms.
    return {};
  }
}

/** Socket.IO `auth` option that fetches a fresh ticket on every connect and reconnect. */
export function socketAuth(cb: (payload: SocketAuthPayload) => void): void {
  void fetchSocketAuth().then(cb);
}
