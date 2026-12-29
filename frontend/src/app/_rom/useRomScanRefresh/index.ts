// useRomScanRefresh: refetch the open ROM when a scan finishes, since scan
// events carry no file rows and the Files tab would keep the stale listing.
import { useRoute } from "vue-router";
import { useRomSync } from "@/app/composables/useRomSync";
import { romIdFromRoute } from "@/app/composables/useRouteRom";
import { useSocketEvent } from "@/app/composables/useSocketEvent";
import type { ScanStatsEvent } from "@/app/stores/scanning";

export function useRomScanRefresh() {
  const route = useRoute();
  const { refetchRom } = useRomSync();

  async function refresh() {
    const romId = romIdFromRoute(route);
    if (romId !== null) await refetchRom(romId);
  }

  useSocketEvent<ScanStatsEvent>("scan:done", () => void refresh(), {
    connect: false,
  });
}
