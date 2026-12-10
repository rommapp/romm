import type { ActivityEntry } from "@/services/api/activity";

export interface PlayingNowPick {
  /** The picked game's longest-running session. The card shows its player. */
  lead: ActivityEntry;
  /** How many distinct players the picked game has, including the lead's. */
  playerCount: number;
  /** The number of other games being played. */
  otherGames: number;
}

function startedAt(entry: ActivityEntry): number {
  return new Date(entry.started_at).getTime();
}

/** Pick the game with the most distinct players, counting a streaming
 *  session's twin entries once. A tie goes to the longest-running game, so the
 *  card stays put. */
export function pickPlayingNow(
  entries: readonly ActivityEntry[],
): PlayingNowPick | null {
  // Oldest first, so each game's first entry is its lead and the map's
  // insertion order settles ties.
  const sorted = [...entries].sort((a, b) => startedAt(a) - startedAt(b));
  const byRom = new Map<number, { lead: ActivityEntry; users: Set<number> }>();
  for (const entry of sorted) {
    const group = byRom.get(entry.rom_id);
    if (group) group.users.add(entry.user_id);
    else
      byRom.set(entry.rom_id, { lead: entry, users: new Set([entry.user_id]) });
  }

  let best: { lead: ActivityEntry; playerCount: number } | null = null;
  for (const { lead, users } of byRom.values()) {
    if (!best || users.size > best.playerCount) {
      best = { lead, playerCount: users.size };
    }
  }

  return best ? { ...best, otherGames: byRom.size - 1 } : null;
}
