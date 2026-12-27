import { io } from "socket.io-client";
import type { NetplaySocket } from "./room";

/** A socket to the netplay server, one per room since a socket can be in only one. */
export function createNetplaySocket(): NetplaySocket {
  return io({
    path: "/netplay/socket.io",
    // Gunicorn runs several workers without sticky sessions, so a polling
    // request can land on a worker that never saw the handshake.
    transports: ["websocket"],
    autoConnect: false,
    forceNew: true,
  });
}
