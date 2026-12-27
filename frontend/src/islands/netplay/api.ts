import type { RoomsResponse } from "@/__generated__";

/** The open streamed rooms for a ROM, the only kind the EmulatorJS menu can join. */
export async function fetchOpenRooms(
  gameId: number,
): Promise<Record<string, RoomsResponse>> {
  try {
    const response = await fetch(`/api/netplay/list?game_id=${gameId}`);
    if (!response.ok) return {};
    const rooms: Record<string, RoomsResponse> = await response.json();
    return Object.fromEntries(
      Object.entries(rooms).filter(([, room]) => room.mode === "stream"),
    );
  } catch (error) {
    console.error("Error fetching netplay rooms:", error);
    return {};
  }
}
