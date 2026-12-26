import { describe, expect, it } from "vitest";
import type { RAGameRomAchievement, SteamAchievement } from "@/__generated__";
import {
  earnedAchievementKeys,
  isAchievementEarned,
  raAchievementRows,
  steamAchievementRows,
} from "./achievements";

function achievement(ra_id: number, badge_id: string): RAGameRomAchievement {
  return {
    ra_id,
    title: null,
    description: null,
    points: null,
    num_awarded: null,
    num_awarded_hardcore: null,
    badge_id,
    badge_url_lock: null,
    badge_path_lock: null,
    badge_url: null,
    badge_path: null,
    display_order: null,
    type: null,
  };
}

describe("isAchievementEarned", () => {
  const shared = [1, 2, 3].map((id) => achievement(id, "217206"));

  it("counts each earned achievement that shares a badge", () => {
    const keys = earnedAchievementKeys([
      { id: "217206", ra_id: 1, date: "2026-01-01" },
      { id: "217206", ra_id: 3, date: "2026-01-01" },
    ]);

    expect(shared.map((a) => isAchievementEarned(a, keys))).toEqual([
      true,
      false,
      true,
    ]);
  });

  it("falls back to the badge for entries synced without an id", () => {
    const keys = earnedAchievementKeys([{ id: "217206", date: "2026-01-01" }]);

    expect(shared.every((a) => isAchievementEarned(a, keys))).toBe(true);
    expect(isAchievementEarned(achievement(4, "other"), keys)).toBe(false);
  });
});

describe("raAchievementRows", () => {
  it("shows the earned badge only for earned achievements", () => {
    const badges = {
      badge_url: "/earned.png",
      badge_url_lock: "/locked.png",
    };
    const rows = raAchievementRows(
      [
        { ...achievement(1, "a"), ...badges },
        { ...achievement(2, "b"), ...badges },
      ],
      [{ id: "a", ra_id: 1, date: "2026-01-01" }],
    );

    expect(rows.map((r) => [r.earned, r.icon])).toEqual([
      [true, "/earned.png"],
      [false, "/locked.png"],
    ]);
  });

  it("marks only the achievements earned in hardcore mode", () => {
    const rows = raAchievementRows(
      [achievement(1, "a"), achievement(2, "a"), achievement(3, "b")],
      [
        {
          id: "a",
          ra_id: 1,
          date: "2026-01-01",
          date_hardcore: "2026-01-01",
        },
        { id: "a", ra_id: 2, date: "2026-01-01" },
      ],
    );

    expect(rows.map((r) => [r.earned, r.hardcore])).toEqual([
      [true, true],
      [true, false],
      [false, false],
    ]);
  });
});

describe("steamAchievementRows", () => {
  function steam(overrides: Partial<SteamAchievement>): SteamAchievement {
    return {
      api_name: "ACH_WIN",
      title: "Winner",
      description: "Win a match",
      hidden: false,
      icon_url: "https://cdn/win.jpg",
      icon_gray_url: "https://cdn/win_gray.jpg",
      icon_file: null,
      icon_gray_file: null,
      global_percent: 12.5,
      icon_path: null,
      icon_gray_path: null,
      ...overrides,
    };
  }

  it("marks unlocked achievements with their unlock time", () => {
    const [earned, locked] = steamAchievementRows(
      [steam({}), steam({ api_name: "ACH_LOSE" })],
      [{ api_name: "ACH_WIN", unlock_time: 1700000000 }],
    );

    expect(earned).toMatchObject({
      earned: true,
      unlockedAt: 1700000000,
      icon: "https://cdn/win.jpg",
      globalPercent: 12.5,
    });
    expect(locked).toMatchObject({
      earned: false,
      unlockedAt: null,
      icon: "https://cdn/win_gray.jpg",
    });
  });

  it("leaves out an unlock time Steam never recorded", () => {
    const [row] = steamAchievementRows(
      [steam({})],
      [{ api_name: "ACH_WIN", unlock_time: 0 }],
    );

    expect(row).toMatchObject({ earned: true, unlockedAt: null });
  });

  it("prefers the stored icons over Steam's CDN", () => {
    const [row] = steamAchievementRows(
      [steam({ icon_gray_path: "/assets/win_gray.jpg" })],
      [],
    );

    expect(row?.icon).toBe("/assets/win_gray.jpg");
  });

  it("falls back to the unlocked icon when there is no locked one", () => {
    const [row] = steamAchievementRows([steam({ icon_gray_url: null })], []);

    expect(row?.icon).toBe("https://cdn/win.jpg");
  });

  it("keeps a hidden achievement secret only while it is locked", () => {
    const rows = steamAchievementRows(
      [steam({ hidden: true }), steam({ api_name: "ACH_LOSE", hidden: true })],
      [{ api_name: "ACH_WIN", unlock_time: 1700000000 }],
    );

    expect(rows.map((r) => r.hidden)).toEqual([false, true]);
  });
});
