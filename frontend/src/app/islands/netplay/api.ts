import type { RoomsResponse } from "@/__generated__";

/** The open netplay rooms for a ROM, or none when the listing fails. */
export async function fetchOpenRooms(
  gameId: number,
): Promise<Record<string, RoomsResponse>> {
  try {
    const response = await fetch(`/api/netplay/list?game_id=${gameId}`);
    if (!response.ok) return {};
    return await response.json();
  } catch (error) {
    console.error("Error fetching netplay rooms:", error);
    return {};
  }
}
