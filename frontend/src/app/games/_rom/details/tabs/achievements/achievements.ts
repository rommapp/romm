import type {
  EarnedAchievement,
  RAGameRomAchievement,
  SteamAchievement,
  SteamEarnedAchievement,
} from "@/__generated__";

/** One achievement as the Achievements tab renders it, from any provider. */
export interface AchievementRow {
  key: string;
  title: string;
  description: string | null;
  /** Image URL for the row's current state, or empty when there is none. */
  icon: string;
  earned: boolean;
  /** True when the achievement was earned in RetroAchievements' hardcore mode. */
  hardcore: boolean;
  /** Seconds since the epoch, when the provider reports when it was earned. */
  unlockedAt: number | null;
  /** A locked achievement whose title and description the provider keeps secret. */
  hidden: boolean;
  points: number | null;
  type: string | null;
  /** Share of the game's players holding it, from 0 to 100. */
  globalPercent: number | null;
}

/** Lookup keys for a user's earned achievements, read by `isAchievementEarned`. */
export function earnedAchievementKeys(
  earned: readonly EarnedAchievement[],
): ReadonlySet<string> {
  // Entries synced before `ra_id` existed carry only the shared badge name.
  return new Set(
    earned.map((e) => (e.ra_id != null ? `ra:${e.ra_id}` : `badge:${e.id}`)),
  );
}

export function isAchievementEarned(
  achievement: RAGameRomAchievement,
  earnedKeys: ReadonlySet<string>,
): boolean {
  if (achievement.ra_id != null && earnedKeys.has(`ra:${achievement.ra_id}`)) {
    return true;
  }
  return Boolean(
    achievement.badge_id && earnedKeys.has(`badge:${achievement.badge_id}`),
  );
}

export function raAchievementRows(
  achievements: readonly RAGameRomAchievement[],
  earnedAchievements: readonly EarnedAchievement[],
): AchievementRow[] {
  const earnedKeys = earnedAchievementKeys(earnedAchievements);
  const hardcoreKeys = earnedAchievementKeys(
    earnedAchievements.filter((e) => e.date_hardcore),
  );
  return achievements.map((a, index) => {
    const earned = isAchievementEarned(a, earnedKeys);
    return {
      key: `ra:${a.ra_id ?? a.title ?? index}`,
      title: a.title ?? "",
      description: a.description,
      icon: (earned ? a.badge_url : a.badge_url_lock) ?? "",
      earned,
      hardcore: isAchievementEarned(a, hardcoreKeys),
      unlockedAt: null,
      hidden: false,
      points: a.points ?? 0,
      type: a.type,
      globalPercent: null,
    };
  });
}

export function steamAchievementRows(
  achievements: readonly SteamAchievement[],
  earned: readonly SteamEarnedAchievement[],
): AchievementRow[] {
  const unlockedAt = new Map(earned.map((e) => [e.api_name, e.unlock_time]));
  return achievements.map((a) => {
    const unlockTime = unlockedAt.get(a.api_name);
    const isEarned = unlockTime !== undefined;
    // A game without a locked icon falls back to the unlocked one, which the
    // tab greys out.
    const icon = isEarned
      ? (a.icon_path ?? a.icon_url)
      : (a.icon_gray_path ?? a.icon_gray_url ?? a.icon_path ?? a.icon_url);
    return {
      key: `steam:${a.api_name}`,
      title: a.title,
      description: a.description,
      icon: icon ?? "",
      earned: isEarned,
      hardcore: false,
      // Steam reports 0 when it never recorded the unlock time.
      unlockedAt: unlockTime ? unlockTime : null,
      hidden: a.hidden && !isEarned,
      points: null,
      type: null,
      globalPercent: a.global_percent,
    };
  });
}
