import type { NetplayMode, RoomsResponse } from "@/__generated__";

/** The rooms of one kind a player of this ROM could enter, or none when the listing fails. */
async function listRooms(
  gameId: number,
  mode: NetplayMode,
): Promise<Record<string, RoomsResponse>> {
  try {
    const response = await fetch(`/api/netplay/list?game_id=${gameId}`);
    if (!response.ok) return {};
    const rooms: Record<string, RoomsResponse> = await response.json();
    return Object.fromEntries(
      Object.entries(rooms).filter(([, room]) => room.mode === mode),
    );
  } catch (error) {
    console.error("Error fetching netplay rooms:", error);
    return {};
  }
}

/** The open streamed rooms for a ROM, the only kind the EmulatorJS menu can join. */
export function fetchOpenRooms(gameId: number) {
  return listRooms(gameId, "stream");
}

/** The open rooms where everyone runs the game, link rooms for other games included. */
export function fetchRollbackRooms(gameId: number) {
  return listRooms(gameId, "rollback");
}
