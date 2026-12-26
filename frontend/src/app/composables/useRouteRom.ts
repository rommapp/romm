// useRouteRom: the DetailedRom the committed route's `:rom` param names, so a
// guard that prefetches the next game leaves this page on its own until then.
import { computed, type ComputedRef } from "vue";
import { type RouteLocationNormalizedLoaded, useRoute } from "vue-router";
import storeRoms, { type DetailedRom } from "@/app/stores/roms";

/** The ROM id in `route`'s `:rom` param, or null on a route without one. */
export function romIdFromRoute(
  route: Pick<RouteLocationNormalizedLoaded, "params">,
): number | null {
  const raw = route.params.rom;
  const id = typeof raw === "string" ? Number(raw) : NaN;
  return Number.isInteger(id) ? id : null;
}

export function useRouteRom(): ComputedRef<DetailedRom | null> {
  const route = useRoute();
  const romsStore = storeRoms();
  return computed(() => {
    const id = romIdFromRoute(route);
    return id === null ? null : romsStore.getDetailedRom(id);
  });
}
