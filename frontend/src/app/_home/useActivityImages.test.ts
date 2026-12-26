import { describe, expect, it } from "vitest";
import type { ActivityEntry } from "@/app/services/api/activity";
import { FRONTEND_RESOURCES_PATH } from "@/app/utils";
import { themedArt } from "@/app/utils/themedArt";
import { useActivityImages } from "./useActivityImages";

function entry(overrides: Partial<ActivityEntry> = {}): ActivityEntry {
  return {
    user_id: 7,
    username: "player",
    avatar_path: "users/7/avatar.png",
    rom_id: 1,
    rom_name: "Game",
    rom_cover_path: "roms/1/1/cover/big.png",
    screenshot_path: "",
    platform_slug: "snes",
    platform_name: "SNES",
    device_id: "device-7",
    device_type: "web",
    started_at: "2026-01-01T10:00:00Z",
    ...overrides,
  };
}

describe("useActivityImages", () => {
  it("builds the cover URL under the frontend resources path", () => {
    const { coverArtSrc } = useActivityImages();

    expect(coverArtSrc(entry())).toBe(
      `${FRONTEND_RESOURCES_PATH}/roms/1/1/cover/big.png`,
    );
  });

  it("returns null for a ROM without a cover", () => {
    const { coverArtSrc } = useActivityImages();

    expect(coverArtSrc(entry({ rom_cover_path: "" }))).toBeNull();
  });

  it("serves an uploaded avatar from the users endpoint", () => {
    const { avatarSrc } = useActivityImages();

    expect(avatarSrc(entry())).toMatch(/^\/api\/users\/7\/avatar/);
  });

  it("falls back to the default avatar when the user has none", () => {
    const { avatarSrc } = useActivityImages();

    expect(avatarSrc(entry({ avatar_path: "" }))).toBe(themedArt.value.avatar);
  });
});
