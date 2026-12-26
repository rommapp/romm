import { defineStore } from "pinia";
import type { ScanStats } from "@/__generated__";
import type { SimpleRom } from "@/app/stores/roms";
import type { Platform } from "./platforms";

/** Scan counts as the socket sends them: null for a user with hidden entries. */
export type ScanStatsEvent = { [K in keyof ScanStats]: ScanStats[K] | null };

export interface ScanningPlatform extends Pick<
  Platform,
  "id" | "name" | "display_name" | "slug" | "fs_slug" | "is_identified"
> {
  roms: SimpleRom[];
  /** Firmware discovered by the running scan, not the platform's total. */
  new_firmware_count: number;
}

export default defineStore("scanning", {
  state: () => ({
    scanning: false,
    /** Whether the running scan was started from this tab, which toasts its end. */
    startedInThisTab: false,
    scanningPlatforms: [] as ScanningPlatform[],
    scanStats: {} as ScanStatsEvent,
  }),

  actions: {
    setScanning(scanning: boolean) {
      this.scanning = scanning;
      if (!scanning) this.startedInThisTab = false;
    },
    setScanStats(stats: ScanStatsEvent) {
      this.scanStats = stats;
    },
    reset() {
      this.scanning = false;
      this.startedInThisTab = false;
      this.scanningPlatforms = [] as ScanningPlatform[];
      this.scanStats = {
        total_platforms: 0,
        scanned_platforms: 0,
        new_platforms: 0,
        identified_platforms: 0,
        total_roms: 0,
        scanned_roms: 0,
        new_roms: 0,
        identified_roms: 0,
        scanned_firmware: 0,
        new_firmware: 0,
        updated_roms: 0,
        new_files: 0,
      };
    },
  },
});
