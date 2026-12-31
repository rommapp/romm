import type { SimpleRom } from "@/app/stores/roms";
import { toBrowserLocale } from "@/app/utils";
import { formatPlaytime } from "@/app/utils/time";

export function playTimeMs(rom: SimpleRom): number {
  return rom.group_play_time_ms ?? rom.rom_user?.play_time_ms ?? 0;
}

export function playTimeLabel(ms: number, locale: string): string {
  return formatPlaytime(ms / 1000, toBrowserLocale(locale)) ?? "—";
}
