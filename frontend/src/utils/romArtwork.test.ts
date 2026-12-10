import { describe, expect, it } from "vitest";
import type { RomFileSchema } from "@/__generated__";
import type { DetailedRom } from "@/stores/roms";
import { mediaKey } from "@/utils/mediaKeys";
import { detailedRomFixture, romFileFixture } from "@/utils/rom.fixtures";
import precedence from "../../../backend/handler/fixtures/artwork_precedence.json";
import { resolveRomArtwork } from "./romArtwork";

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
    category: "game",
    ...overrides,
  });
}

function romWithFiles(
  files: RomFileSchema[],
  overrides: Partial<DetailedRom> = {},
): DetailedRom {
  return detailedRomFixture({
    updated_at: "2024-01-01T00:00:00Z",
    files,
    ...overrides,
  });
}

describe("resolveRomArtwork — cover", () => {
  it("leads with the rom's own cover, already a browser-ready URL", () => {
    const rom = romWithFiles([], {
      path_cover_large: "/assets/romm/resources/roms/1/1/cover/big.png?ts=x",
      ss_metadata: { logo_path: "roms/1/1/logo/logo.png" },
    });
    const entries = resolveRomArtwork(rom);

    expect(entries.map((e) => e.key)).toEqual([
      "artwork:cover",
      "artwork:logo",
    ]);
    expect(entries[0]?.url).toBe(
      "/assets/romm/resources/roms/1/1/cover/big.png?ts=x",
    );
  });

  it("falls back to the provider cover when nothing was stored locally", () => {
    const rom = romWithFiles([], {
      path_cover_large: "",
      path_cover_small: "",
      url_cover: "https://provider.example/cover.png",
    });

    expect(resolveRomArtwork(rom)[0]?.url).toBe(
      "https://provider.example/cover.png",
    );
  });

  it("omits the cover when the rom has none", () => {
    const rom = romWithFiles([], {
      path_cover_large: "",
      path_cover_small: "",
    });

    expect(resolveRomArtwork(rom)).toHaveLength(0);
  });
});

describe("resolveRomArtwork — scraped resources", () => {
  it("includes the ScreenScraper box front, which no other surface shows", () => {
    const rom = romWithFiles([], {
      ss_metadata: {
        box2d_path: "roms/1/1/box2d/box2d.png",
        box2d_back_path: "roms/1/1/box2d_back/box2d_back.png",
      },
    });
    const entries = resolveRomArtwork(rom);

    expect(entries.map((e) => e.key)).toEqual([
      "artwork:box2d",
      "artwork:box2d_back",
    ]);
    expect(entries[0]?.url).toContain("roms/1/1/box2d/box2d.png");
  });

  it("fills box art ScreenScraper lacks from LaunchBox", () => {
    const rom = romWithFiles([], {
      ss_metadata: { box2d_path: "roms/1/1/box2d/ss.png" },
      launchbox_metadata: {
        box2d_path: "roms/1/1/box2d/lb.png",
        box2d_back_path: "roms/1/1/box2d_back/box2d_back.png",
        box2d_side_path: "roms/1/1/box2d_side/box2d_side.png",
        box3d_path: "roms/1/1/box3d/box3d.png",
      },
    });
    const entries = resolveRomArtwork(rom);

    expect(entries.map((e) => e.key)).toEqual([
      "artwork:box3d",
      "artwork:box2d",
      "artwork:box2d_back",
      "artwork:box2d_side",
    ]);
    expect(entries[1]?.url).toContain("roms/1/1/box2d/ss.png");
  });

  it("omits the box front when it was not stored locally", () => {
    const rom = romWithFiles([], {
      ss_metadata: { box2d_url: "https://screenscraper.example.com/box-2D" },
    });

    expect(resolveRomArtwork(rom)).toHaveLength(0);
  });

  it("lists the art of every disc of a multi-disc game", () => {
    const rom = romWithFiles([], {
      ss_metadata: {
        physical_path: "roms/1/1/physical/physical.png",
        physical_disc: 1,
        physical_extra_discs: [
          {
            disc: 2,
            url: "https://screenscraper.example.com/support-2D[2]",
            path: "roms/1/1/physical/physical_disc2.png",
          },
          {
            disc: 3,
            url: "https://screenscraper.example.com/support-2D[3]",
            path: null,
          },
        ],
      },
    });
    const entries = resolveRomArtwork(rom);

    expect(entries.map((e) => e.key)).toEqual([
      "artwork:physical",
      "artwork:physical_disc2",
    ]);
    expect(entries.map((e) => e.label)).toEqual([
      "Physical media (disc 1)",
      "Physical media (disc 2)",
    ]);
    expect(entries[1]?.url).toContain("roms/1/1/physical/physical_disc2.png");
  });

  it("keeps the plain label when no other disc has art on disk", () => {
    const rom = romWithFiles([], {
      ss_metadata: {
        physical_path: "roms/1/1/physical/physical.png",
        physical_disc: 1,
        physical_extra_discs: [
          {
            disc: 2,
            url: "https://screenscraper.example.com/support-2D[2]",
            path: null,
          },
        ],
      },
    });

    expect(resolveRomArtwork(rom).map((e) => e.label)).toEqual([
      "Physical media",
    ]);
  });
});

describe("resolveRomArtwork — library media files", () => {
  it("includes image files as non-video entries pointing at the content endpoint", () => {
    const rom = romWithFiles([makeFile({ id: 7, file_name: "artwork.png" })]);
    const entries = resolveRomArtwork(rom);

    expect(entries).toHaveLength(1);
    expect(entries[0]?.isVideo).toBe(false);
    expect(entries[0]?.label).toBe("artwork");
    expect(entries[0]?.url).toContain("/api/roms/7/files/content/artwork.png");
  });

  it("includes video files as video entries", () => {
    const rom = romWithFiles([makeFile({ id: 3, file_name: "trailer.mp4" })]);
    const entries = resolveRomArtwork(rom);

    expect(entries).toHaveLength(1);
    expect(entries[0]?.isVideo).toBe(true);
    expect(entries[0]?.label).toBe("trailer");
  });

  it("ignores files that are not a known media type", () => {
    const rom = romWithFiles([
      makeFile({ id: 1, file_name: "game.bin" }),
      makeFile({ id: 2, file_name: "notes.txt" }),
    ]);
    expect(resolveRomArtwork(rom)).toHaveLength(0);
  });

  // Chrome and Firefox render no JPEG XL, and the probe has not decoded here.
  it("leaves out JPEG XL images until the browser shows it can render them", () => {
    const rom = romWithFiles([
      makeFile({ id: 1, file_name: "cover.jxl" }),
      makeFile({ id: 2, file_name: "back.png" }),
    ]);
    expect(resolveRomArtwork(rom).map((i) => i.label)).toEqual(["back"]);
  });

  it("skips categories that have their own surface", () => {
    const rom = romWithFiles([
      makeFile({ id: 1, file_name: "shot.png", category: "screenshot" }),
      makeFile({ id: 2, file_name: "track.mp4", category: "soundtrack" }),
      makeFile({ id: 3, file_name: "book.png", category: "manual" }),
      makeFile({ id: 4, file_name: "keep.png", category: "game" }),
    ]);
    const entries = resolveRomArtwork(rom);

    expect(entries).toHaveLength(1);
    expect(entries[0]?.label).toBe("keep");
  });

  it("ignores media nested inside the game's own data", () => {
    const rom = romWithFiles([
      makeFile({
        id: 1,
        file_name: "Demo101_0.mp4",
        file_path: "platform/roms/game/content/Movie",
        full_path: "platform/roms/game/content/Movie/Demo101_0.mp4",
        is_top_level: false,
        category: null,
      }),
      makeFile({ id: 2, file_name: "trailer.mp4" }),
    ]);
    const entries = resolveRomArtwork(rom);

    expect(entries).toHaveLength(1);
    expect(entries[0]?.label).toBe("trailer");
  });

  it("orders image files before video files", () => {
    const rom = romWithFiles([
      makeFile({ id: 1, file_name: "clip.mp4" }),
      makeFile({ id: 2, file_name: "pic.jpg" }),
    ]);
    const entries = resolveRomArtwork(rom);

    expect(entries.map((e) => e.isVideo)).toEqual([false, true]);
  });
});

describe("resolveRomArtwork (clip posters)", () => {
  it("shows the title screen in every clip's box", () => {
    const rom = romWithFiles([makeFile({ id: 3, file_name: "trailer.mp4" })], {
      path_video: "roms/1/1/video/video.mp4",
      ss_metadata: { title_screen_path: "roms/1/1/title_screen/title.png" },
      merged_screenshots: ["/assets/romm/resources/roms/1/1/screenshots/0.jpg"],
    });
    const entries = resolveRomArtwork(rom);
    const title = entries.find((e) => e.key === "artwork:title_screen")?.url;

    expect(title).toBeDefined();
    expect(entries.filter((e) => e.isVideo).map((e) => e.poster)).toEqual([
      title,
      title,
    ]);
  });

  it("falls back to the first screenshot without a title screen", () => {
    const rom = romWithFiles([], {
      path_video: "roms/1/1/video/video.mp4",
      merged_screenshots: ["/shots/0.jpg", "/shots/1.jpg"],
    });

    expect(resolveRomArtwork(rom).find((e) => e.isVideo)?.poster).toBe(
      "/shots/0.jpg",
    );
  });

  it("leaves a clip without a poster when the game has no still", () => {
    const rom = romWithFiles([], { path_video: "roms/1/1/video/video.mp4" });

    expect(
      resolveRomArtwork(rom).find((e) => e.isVideo)?.poster,
    ).toBeUndefined();
  });
});

describe("resolveRomArtwork (YouTube)", () => {
  it("adds an embed entry from the scraped id", () => {
    const rom = romWithFiles([], { youtube_video_id: "abc123" });
    const entry = resolveRomArtwork(rom).find((e) => e.youtubeId);

    expect(entry?.key).toBe("artwork:youtube");
    expect(entry?.youtubeId).toBe("abc123");
  });

  it("prefers the manual override over the scraped id", () => {
    const rom = romWithFiles([], {
      youtube_video_id: "scraped",
      manual_metadata: { youtube_video_id: "manual" },
    });

    expect(resolveRomArtwork(rom).find((e) => e.youtubeId)?.youtubeId).toBe(
      "manual",
    );
  });

  it("adds nothing without an id", () => {
    expect(resolveRomArtwork(romWithFiles([])).some((e) => e.youtubeId)).toBe(
      false,
    );
  });
});

// The backend's /api/roms/media resolves the same slots from this table.
describe("resolveRomArtwork: backend precedence parity", () => {
  type Source = "ss" | "gamelist" | "launchbox";
  type Candidate = { source: Source; type: string };
  const sources: Source[] = ["ss", "gamelist", "launchbox"];
  const slots = precedence.slots as Record<string, Candidate[]>;
  const extraDiscs = precedence.extra_discs as Record<string, Source[]>;

  function romWith(paths: Candidate[], extraDisc?: Candidate[]): DetailedRom {
    const ss: NonNullable<DetailedRom["ss_metadata"]> = {};
    const gamelist: NonNullable<DetailedRom["gamelist_metadata"]> = {};
    const launchbox: NonNullable<DetailedRom["launchbox_metadata"]> = {};
    const metadata = { ss, gamelist, launchbox };
    for (const { source, type } of paths) {
      Object.assign(metadata[source], {
        [`${type}_path`]: `${source}/${type}`,
      });
    }
    for (const { source, type } of extraDisc ?? []) {
      Object.assign(metadata[source], {
        [`${type}_extra_discs`]: [
          { disc: 2, path: `${source}/${type}_disc2`, url: null },
        ],
      });
    }
    return romWithFiles([], {
      path_cover_large: "",
      path_cover_small: "",
      url_cover: "",
      ss_metadata: ss,
      gamelist_metadata: gamelist,
      launchbox_metadata: launchbox,
    });
  }

  // `video` reads rom.path_video, which the backend resolves; its tests cover that chain.
  const slotEntries = Object.entries(slots).filter(
    ([slot]) => slot !== "video",
  );

  it.each(slotEntries)("%s shows its candidates in order", (slot, chain) => {
    const mainType = chain[0]!.type;
    const others = sources
      .filter((source) => !chain.some((c) => c.source === source))
      .map((source) => ({ source, type: mainType }));

    chain.forEach((winner, start) => {
      const entry = resolveRomArtwork(
        romWith([...chain.slice(start), ...others]),
      ).find((e) => e.key === mediaKey.artwork(slot));
      expect(entry?.url).toContain(`${winner.source}/${winner.type}`);
    });

    const unlisted = resolveRomArtwork(romWith(others)).find(
      (e) => e.key === mediaKey.artwork(slot),
    );
    expect(unlisted).toBeUndefined();
  });

  it.each(Object.entries(extraDiscs))(
    "%s shows extra discs only from its listed sources",
    (type, listed) => {
      const entries = resolveRomArtwork(
        romWith(
          [],
          sources.map((source) => ({ source, type })),
        ),
      );
      const discUrls = entries
        .filter((e) => e.key === mediaKey.artwork(`${type}_disc2`))
        .map((e) => e.url);

      expect(discUrls).toHaveLength(listed.length);
      listed.forEach((source) => {
        expect(
          discUrls.some((url) => url.includes(`${source}/${type}_disc2`)),
        ).toBe(true);
      });
    },
  );
});
