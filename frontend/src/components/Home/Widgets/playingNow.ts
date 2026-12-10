import type { ActivityEntry } from "@/services/api/activity";

export interface PlayingNowPick {
  /** The longest-running session of the picked game; names its player. */
  lead: ActivityEntry;
  /** Distinct players on the picked game, including the lead. */
  playerCount: number;
  /** Distinct games being played besides the picked one. */
  otherGames: number;
}

function startedAt(entry: ActivityEntry): number {
  return new Date(entry.started_at).getTime();
}

/** The game with the most distinct users (a streaming session's twin entries
 *  count once), ties going to the longest-running one so the card stays put. */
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
