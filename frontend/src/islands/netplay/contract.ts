import type { HeartbeatResponse } from "@/__generated__";

// Declared by hand until the types are generated from a backend that has them.

/** A player as the server lists them, keyed by player id in the room. */
export interface RoomPlayer {
  socketId: string;
  player_name: string;
  playerId?: string | null;
  /** The seat, from 0 for whoever opened the room. */
  slot?: number;
  /** The game this player brought, their own cartridge in a link room. */
  game_id?: string | number;
}

export type RoomPlayers = Record<string, RoomPlayer>;

/** An open room in `GET /api/netplay/list`. */
export interface OpenRoom {
  room_name: string;
  current: number;
  max: number;
  player_name: string;
  hasPassword: boolean;
  mode?: "rollback" | null;
  core?: string | null;
  link?: boolean;
}

type Emulation = HeartbeatResponse["EMULATION"] & {
  EJS_ROLLBACK_CORES?: Record<string, string[]>;
};

/** The cores online play can use on a platform, best first. */
export function rollbackCores(
  emulation: HeartbeatResponse["EMULATION"],
  platformSlug: string,
): string[] {
  const { EJS_ROLLBACK_CORES: cores } = emulation as Emulation;
  return cores?.[platformSlug.toLowerCase()] ?? [];
}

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
