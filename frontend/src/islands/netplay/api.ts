import type { RoomsResponse } from "@/__generated__";

/** The rooms a player of this ROM can join, including link rooms opened with other games, or none when the listing fails. */
export async function fetchRooms(
  gameId: number,
): Promise<Record<string, RoomsResponse>> {
  try {
    const response = await fetch(`/api/netplay/list?game_id=${gameId}`);
    return response.ok ? await response.json() : {};
  } catch (error) {
    console.error("Error fetching netplay rooms:", error);
    return {};
  }
}
