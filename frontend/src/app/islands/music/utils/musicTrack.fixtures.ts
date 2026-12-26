import type { MusicTrackSchema } from "@/__generated__";

export function musicTrackFixture(
  overrides: Partial<MusicTrackSchema> = {},
): MusicTrackSchema {
  return {
    rom_file_id: 1,
    rom_id: 1,
    file_name: "track.mp3",
    added_at: "2026-09-16T12:00:00Z",
    platform_id: 1,
    platform_slug: "nes",
    platform_name: "NES",
    stream_url: "/api/roms/1/files/content/track.mp3",
    ...overrides,
  };
}
