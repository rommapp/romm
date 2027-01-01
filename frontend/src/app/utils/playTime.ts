import type { SimpleRom } from "@/app/stores/roms";
import { toBrowserLocale } from "@/app/utils";
import { formatPlaytime } from "@/app/utils/time";

export function playTimeMs(rom: SimpleRom): number {
  return rom.group_play_time_ms ?? rom.rom_user?.play_time_ms ?? 0;
}

/** The playtime as text, or null when it rounds to zero minutes. */
export function formatPlayTimeMs(ms: number, locale: string): string | null {
  return formatPlaytime(ms / 1000, toBrowserLocale(locale));
}

export function playTimeLabel(ms: number, locale: string): string {
  return formatPlayTimeMs(ms, locale) ?? "—";
}
