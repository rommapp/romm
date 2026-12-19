import { io } from "socket.io-client";
import { socketAuth } from "@/services/socket-auth";

export default io({
  path: "/ws/socket.io/",
  transports: ["websocket", "polling"],
  autoConnect: false,
  auth: socketAuth,
});
