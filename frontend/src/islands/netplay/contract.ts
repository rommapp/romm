// The Socket.IO side of a rollback room, which the OpenAPI schema does not cover.

/** A player as the server lists them, keyed by player id in the room. */
export interface RoomPlayer {
  socketId: string;
  player_name: string;
  /** The seat, from 0 for whoever opened the room. */
  slot: number;
  /** The game this player brought, their own cartridge in a link room. */
  game_id: string;
  /** False while the server holds the seat of a player whose socket dropped. */
  connected: boolean;
}

export type RoomPlayers = Record<string, RoomPlayer>;

/** Why the server refused a room, by the text it answers with. */
export const REFUSALS = {
  "Different emulator build": "build",
  "Room not found": "missing",
  "Room is full": "full",
  "Incorrect password": "password",
  "Not authorized to join this room": "forbidden",
  "Not authorized to open a room for this game": "forbidden",
  "This game cannot use a link cable": "noLink",
  "Room is busy, try again": "busy",
  "Player already in room": "duplicate",
} as const;

export type Refusal = (typeof REFUSALS)[keyof typeof REFUSALS] | "offline";

export class RoomRefused extends Error {
  readonly reason: Refusal | "unknown";

  constructor(answer: string) {
    super(answer);
    this.reason =
      answer in REFUSALS
        ? REFUSALS[answer as keyof typeof REFUSALS]
        : "unknown";
  }
}
