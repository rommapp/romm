import { afterEach, describe, expect, it, vi } from "vitest";
import type { RomFileSchema, UserScreenshotSchema } from "@/__generated__";
import type { DetailedRom } from "@/app/stores/roms";
import {
  detailedRomFixture,
  romFileFixture,
  romUserFixture,
} from "@/app/utils/rom.fixtures";
import {
  PINNED_MEDIA_MAX_ITEMS,
  defaultPinnedMediaKeys,
  resolvePinnedMedia,
  romArtworkItems,
  romFolderScreenshots,
  togglePinnedMediaKey,
} from "./pinnedMedia";

const jxl = vi.hoisted(() => ({ renders: false }));
vi.mock("@/app/utils/imageSupport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/app/utils/imageSupport")>()),
  canRenderJxl: () => jxl.renders,
}));
afterEach(() => {
  jxl.renders = false;
});

function makeFile(overrides: Partial<RomFileSchema>): RomFileSchema {
  return romFileFixture({
    file_name: "file.bin",
    file_path: "platform/roms/game",
    file_size_bytes: 10,
    full_path: "platform/roms/game/file.bin",
    is_top_level: true,
    created_at: "2024-01-01T00:00:00Z",
    updated_at: "2024-01-01T00:00:00Z",
    last_modified: "2024-01-01T00:00:00Z",
    ...overrides,
  });
}

const folderShot = makeFile({
  id: 5,
  file_name: "shot.png",
  file_path: "platform/roms/game/screenshots",
  full_path: "platform/roms/game/screenshots/shot.png",
  is_top_level: false,
  category: "screenshot",
});
const trailer = makeFile({ id: 6, file_name: "trailer.mp4" });
const fanart = makeFile({ id: 7, file_name: "fanart.png" });

function romWithPins(
  pinnedMedia: string[] | null,
  overrides: Partial<DetailedRom> = {},
): DetailedRom {
  return detailedRomFixture({
    updated_at: "2024-01-01T00:00:00Z",
    full_path: "platform/roms/game",
    merged_screenshots: ["/assets/romm/resources/roms/1/1/screenshots/0.jpg"],
    files: [folderShot, trailer, fanart],
    resolved_artwork: [
      {
        slot: "cover",
        url: "/assets/romm/resources/roms/1/1/cover/big.png",
      },
      {
        slot: "file",
        url: "/api/roms/7/files/content/fanart.png?ts=x",
        file_id: 7,
        file_name: "fanart.png",
      },
      {
        slot: "file",
        url: "/api/roms/6/files/content/trailer.mp4?ts=x",
        is_video: true,
        file_id: 6,
        file_name: "trailer.mp4",
      },
    ],
    all_user_screenshots: [
      { id: 9, download_path: "/api/screenshots/9/content/mine.png" },
    ] as UserScreenshotSchema[],
    rom_user: romUserFixture({ pinned_media: pinnedMedia }),
    ...overrides,
  });
}

describe("romFolderScreenshots", () => {
  it("keeps only images under the screenshots folder", () => {
    const notes = makeFile({
      id: 8,
      file_name: "notes.txt",
      full_path: "platform/roms/game/screenshots/notes.txt",
    });
    const rom = romWithPins(null, { files: [folderShot, fanart, notes] });

    expect(romFolderScreenshots(rom)).toEqual([folderShot]);
  });
});

describe("defaultPinnedMediaKeys", () => {
  it("selects scraped and folder screenshots, then videos", () => {
    expect(defaultPinnedMediaKeys(romWithPins(null))).toEqual([
      "scraped:/assets/romm/resources/roms/1/1/screenshots/0.jpg",
      "file:5",
      "file:6",
    ]);
  });

  it("includes the YouTube embed", () => {
    const rom = romWithPins(null, { youtube_video_id: "abc123" });

    expect(defaultPinnedMediaKeys(rom)).toContain("artwork:youtube");
  });

  it("caps the selection at the pin limit", () => {
    const rom = romWithPins(null, {
      merged_screenshots: Array.from(
        { length: PINNED_MEDIA_MAX_ITEMS + 5 },
        (_, i) => `/shots/${i}.jpg`,
      ),
    });

    expect(defaultPinnedMediaKeys(rom)).toHaveLength(PINNED_MEDIA_MAX_ITEMS);
  });
});

describe("resolvePinnedMedia", () => {
  it("falls back to the default selection until the user pins anything", () => {
    const items = resolvePinnedMedia(romWithPins(null));

    expect(items.map((item) => item.key)).toEqual(
      defaultPinnedMediaKeys(romWithPins(null)),
    );
    expect(items[2]?.isVideo).toBe(true);
  });

  it("follows the pinned order across every media source", () => {
    const rom = romWithPins(["screenshot:9", "file:7", "artwork:cover"], {
      path_cover_large: "/assets/romm/resources/roms/1/1/cover/big.png",
    });

    expect(resolvePinnedMedia(rom).map((item) => item.url)).toEqual([
      "/api/screenshots/9/content/mine.png",
      expect.stringContaining("/api/roms/7/files/content/fanart.png"),
      "/assets/romm/resources/roms/1/1/cover/big.png",
    ]);
  });

  it("skips keys whose media is gone", () => {
    const rom = romWithPins(["file:404", "screenshot:9"]);

    expect(resolvePinnedMedia(rom).map((item) => item.key)).toEqual([
      "screenshot:9",
    ]);
  });

  it("shows nothing once everything is unpinned", () => {
    expect(resolvePinnedMedia(romWithPins([]))).toEqual([]);
  });
});

describe("togglePinnedMediaKey", () => {
  it("appends a new key and removes a pinned one", () => {
    expect(togglePinnedMediaKey(["file:1"], "file:2")).toEqual([
      "file:1",
      "file:2",
    ]);
    expect(togglePinnedMediaKey(["file:1", "file:2"], "file:1")).toEqual([
      "file:2",
    ]);
  });
});

describe("romArtworkItems", () => {
  function romWithArtwork(
    artwork: DetailedRom["resolved_artwork"],
    overrides: Partial<DetailedRom> = {},
  ): DetailedRom {
    return romWithPins(null, {
      resolved_artwork: artwork,
      merged_screenshots: [],
      ...overrides,
    });
  }

  it("labels each slot and keys it for pinning", () => {
    const items = romArtworkItems(
      romWithArtwork([
        { slot: "cover", url: "/cover.png" },
        { slot: "box3d", url: "/box3d.png" },
        { slot: "file", url: "/f.png", file_id: 3, file_name: "Box Art.png" },
      ]),
    );

    expect(items.map((item) => [item.key, item.label])).toEqual([
      ["artwork:cover", "Cover art"],
      ["artwork:box3d", "Box (3D)"],
      ["file:3", "Box Art"],
    ]);
  });

  it("lists the hero only when it isn't the fan art again", () => {
    const fanart = { slot: "fanart", url: "/fanart.png" };
    const slots = (heroUrl: string) =>
      romArtworkItems(
        romWithArtwork([fanart, { slot: "hero", url: heroUrl }]),
      ).map((item) => item.key);

    expect(slots("/hero.png")).toEqual(["artwork:fanart", "artwork:hero"]);
    expect(slots("/fanart.png")).toEqual(["artwork:fanart"]);

    jxl.renders = true;
    expect(slots("/fanart.png")).toEqual(["artwork:fanart"]);
  });

  it("labels physical media by disc only when later discs have art", () => {
    const disc1 = { slot: "physical", url: "/d1.png", disc: 1 };
    const disc2 = { slot: "physical_disc2", url: "/d2.png", disc: 2 };

    expect(
      romArtworkItems(romWithArtwork([disc1, disc2])).map((i) => i.label),
    ).toEqual(["Physical media (disc 1)", "Physical media (disc 2)"]);
    expect(romArtworkItems(romWithArtwork([disc1]))[0]?.label).toBe(
      "Physical media",
    );
  });

  it("leaves out JPEG XL images until the browser shows it can render them", () => {
    const items = romArtworkItems(
      romWithArtwork([
        { slot: "file", url: "/a.jxl", file_id: 1, file_name: "art.jxl" },
      ]),
    );

    expect(items).toEqual([]);
  });

  it("shows the title screen in each clip's box, else the first screenshot", () => {
    const clip = { slot: "video", url: "/v.mp4", is_video: true };

    expect(
      romArtworkItems(
        romWithArtwork([{ slot: "title_screen", url: "/title.png" }, clip]),
      )[1]?.poster,
    ).toBe("/title.png");
    expect(
      romArtworkItems(
        romWithArtwork([clip], { merged_screenshots: ["/shot.png"] }),
      )[0]?.poster,
    ).toBe("/shot.png");
    expect(romArtworkItems(romWithArtwork([clip]))[0]?.poster).toBeUndefined();
  });

  it("places the YouTube embed before library files, preferring the manual id", () => {
    const items = romArtworkItems(
      romWithArtwork(
        [
          { slot: "logo", url: "/logo.png" },
          { slot: "file", url: "/f.png", file_id: 3, file_name: "f.png" },
        ],
        {
          youtube_video_id: "scraped",
          manual_metadata: { youtube_video_id: "manual" },
        },
      ),
    );

    expect(items.map((item) => item.key)).toEqual([
      "artwork:logo",
      "artwork:youtube",
      "file:3",
    ]);
    expect(items[1]?.youtubeId).toBe("manual");
  });
});
