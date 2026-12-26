// useScanLifecycle: global wire-up between the scan socket events and the
// `scanning` Pinia store. Mounted once at the top of the v2 tree (AppLayout)
// so the navbar's ScanningIndicator, the dedicated /scan view, and anyone
// else reading `scanning` / `scanningPlatforms` / `scanStats` always see
// the same truth, even when the user navigates between routes mid-scan.
//
// Events handled:
//   * `scan:scanning_platform`: backend announces the platform it's about
//                                to process; push it onto the live log so
//                                the /scan view can render a panel for it.
//   * `scan:scanning_rom`:      per-ROM update during a scan. Batched on
//                                a 100ms debounce window so a thousand
//                                rapid-fire updates don't tank rendering.
//   * `scan:update_stats`:      periodic progress; keep `scanStats` fresh.
//   * `scan:done`:              scan finished; persist the final stats,
//                                flip `scanning` off so the indicator hides,
//                                then refetch platforms and collections to
//                                reconcile counts and sizes.
//   * `scan:done_ko`:           scan errored; flip `scanning` off.
//
// Only the tab that started the scan toasts its end; other affected users
// get a notification.
//
// Events alone can't tell a tab that loads mid-scan what's going on, so
// install also reconciles against the running RQ job; see
// `reconcileWithRunningScan` below.
//
// `useSocketEvent` is the typed subscription wrapper that auto-cleans up
// on unmount; since AppLayout never unmounts during normal use the
// listeners effectively live for the session.
import { useDebounceFn } from "@vueuse/core";
import type { Emitter } from "mitt";
import { inject, watch } from "vue";
import type { ScanTaskStatusResponse } from "@/__generated__";
import { useSocketEvent } from "@/composables/useSocketEvent";
import i18n from "@/locales";
import platformApi from "@/services/api/platform";
import taskApi from "@/services/api/task";
import storeAuth from "@/stores/auth";
import storeCollections from "@/stores/collections";
import storeGalleryRoms from "@/stores/galleryRoms";
import storePlatforms from "@/stores/platforms";
import storeRoms, { type SimpleRom } from "@/stores/roms";
import storeScanning, {
  type ScanningPlatform,
  type ScanStatsEvent,
} from "@/stores/scanning";
import type { Events } from "@/types/emitter";

/** `scan:scanning_rom` payload; `is_new` marks a ROM this scan added. */
type ScanningRom = SimpleRom & { is_new: boolean };

export function installScanLifecycle() {
  const scanningStore = storeScanning();
  const romsStore = storeRoms();
  const collectionsStore = storeCollections();
  const platformsStore = storePlatforms();
  const galleryRomsStore = storeGalleryRoms();
  const authStore = storeAuth();
  const emitter = inject<Emitter<Events>>("emitter");

  useSocketEvent<ScanningPlatform>(
    "scan:scanning_platform",
    ({
      name,
      display_name,
      slug,
      id,
      fs_slug,
      is_identified,
      new_firmware_count,
    }) => {
      scanningStore.setScanning(true);
      // De-dupe by display_name so a re-scan of the same platform
      // doesn't render two panels for it.
      scanningStore.scanningPlatforms = scanningStore.scanningPlatforms.filter(
        (p) => p.display_name !== display_name,
      );
      // Prepend so the platform being scanned right now stays at the top of
      // the live log, where progress can be followed without scrolling.
      scanningStore.scanningPlatforms.unshift({
        name,
        display_name,
        slug,
        id,
        fs_slug,
        roms: [],
        new_firmware_count,
        is_identified,
      });

      // Surface brand-new platforms the moment the scan reaches them. The
      // socket payload is a partial, so fetch the full PlatformSchema.
      if (!platformsStore.has(id)) {
        platformApi
          .getPlatform(id)
          .then(({ data }) => {
            if (!platformsStore.has(data.id)) platformsStore.add(data);
          })
          .catch((error) => console.error(error));
      }
    },
  );

  // Batch per-ROM updates so a fast scan doesn't trigger one render per
  // ROM. Queue drains every 100ms; matches the v1 behavior. Stored
  // outside the handler so multiple events share the same queue + flush.
  const romUpdateQueue: ScanningRom[] = [];
  // A new ROM emits several times, and a platform event can rebuild the live
  // log between those emits, so each new ROM is counted once by id.
  const countedNewRomIds = new Set<number>();
  const refreshGallery = useDebounceFn(
    () => {
      galleryRomsStore.invalidateWindows();
      void galleryRomsStore.fetchInitialMetadata();
    },
    250,
    { maxWait: 1000 },
  );
  const processRomUpdates = useDebounceFn(() => {
    if (romUpdateQueue.length === 0) return;
    const updates = romUpdateQueue.splice(0, romUpdateQueue.length);
    updates.forEach(({ is_new: isNew, ...rom }) => {
      // Home's "recently added" row takes new ROMs at the top; a rescanned
      // one is refreshed where it already sits.
      if (isNew) {
        romsStore.removeFromRecent(rom);
        romsStore.addToRecent(rom);
        if (!countedNewRomIds.has(rom.id)) {
          countedNewRomIds.add(rom.id);
          // The gallery/nav getters gate on `rom_count > 0`, so this is what
          // makes a freshly-scanned platform render mid-scan.
          const storePlatform = platformsStore.get(rom.platform_id);
          if (storePlatform) storePlatform.rom_count += 1;
        }
      } else if (romsStore.recentRoms.some((r) => r.id === rom.id)) {
        romsStore.recentRoms = romsStore.recentRoms.map((r) =>
          r.id === rom.id ? rom : r,
        );
      }

      // If the user is currently looking at the gallery of the platform
      // being scanned, refresh from the server to preserve sorting/filtering.
      if (galleryRomsStore.currentPlatform?.id === rom.platform_id) {
        void refreshGallery();
      }

      let scannedPlatform = scanningStore.scanningPlatforms.find(
        (p) => p.fs_slug === rom.platform_fs_slug,
      );

      // The socket may have dropped the `scan:scanning_platform` event. Add
      // the platform synthetically so the user still sees something.
      if (!scannedPlatform) {
        scanningStore.scanningPlatforms.unshift({
          name: rom.platform_display_name,
          display_name: rom.platform_display_name,
          slug: rom.platform_slug,
          id: rom.platform_id,
          fs_slug: rom.platform_fs_slug,
          is_identified: true,
          roms: [],
          new_firmware_count: 0,
        });
        scannedPlatform = scanningStore.scanningPlatforms.at(0)!;
      }

      const existingInPlatform = scannedPlatform.roms.find(
        (r) => r.id === rom.id,
      );
      if (existingInPlatform) {
        scannedPlatform.roms = scannedPlatform.roms.map((r) =>
          r.id === rom.id ? rom : r,
        );
      } else {
        // Newest ROM first, same as platforms, so the most recent stays on top.
        scannedPlatform.roms.unshift(rom);
      }
    });
  }, 100);

  useSocketEvent<ScanningRom>("scan:scanning_rom", (rom) => {
    scanningStore.setScanning(true);
    romUpdateQueue.push(rom);
    void processRomUpdates();
  });

  // Stats are the only event a scan emits continuously: `scanning_platform`
  // fires once per platform, and `scanning_rom` only for ROMs the scan adds or
  // changes, so a scan over a settled library can go a long while emitting
  // nothing else. Flipping `scanning` here is what lets a tab that missed the
  // start of the scan catch up on the next tick.
  useSocketEvent<ScanStatsEvent>("scan:update_stats", (stats) => {
    scanningStore.setScanning(true);
    scanningStore.setScanStats(stats);
  });

  useSocketEvent<ScanStatsEvent>("scan:done", (stats) => {
    markScanEnded();
    // Apply the last ROM batch now, or its count bumps would land on the
    // platforms refetched below.
    processRomUpdates.flush();
    countedNewRomIds.clear();
    const startedHere = scanningStore.startedInThisTab;
    scanningStore.setScanStats(stats);
    scanningStore.setScanning(false);
    // Reconcile against the backend once the scan settles: pick up anything
    // the live updates missed and correct rom_counts that drifted. A load
    // already running may predate the scan, so this one starts after it.
    void platformsStore.fetchPlatforms({ force: true });
    void collectionsStore.refreshVirtualCollections();
    // The store logs a failed load.
    void Promise.allSettled([
      collectionsStore.fetchCollections(),
      collectionsStore.fetchSmartCollections(),
    ]);
    if (!startedHere) return;
    emitter?.emit("snackbarShow", {
      msg: i18n.global.t("notifications.scan-completed"),
      color: "success",
      icon: "mdi-check-bold",
      timeout: 4000,
    });
  });

  useSocketEvent<string>("scan:done_ko", (msg) => {
    markScanEnded();
    // Apply the last ROM batch while its counted ids are still known.
    processRomUpdates.flush();
    countedNewRomIds.clear();
    const startedHere = scanningStore.startedInThisTab;
    scanningStore.setScanning(false);
    if (!startedHere) return;
    emitter?.emit("snackbarShow", {
      msg: i18n.global.t("scan.scan-failed-error", { error: msg }),
      color: "error",
      icon: "mdi-close-circle",
      timeout: 6000,
    });
  });

  // Reconcile with the scan the server is actually running. Without this a
  // tab that loads mid-scan (refresh, second tab, another device) shows the
  // /scan empty state and an armed "Start scan" button until an event lands.
  //
  // `/tasks/status` requires `tasks.run`. Users without it, such as editors, only
  // learn about a running scan from its next socket event.
  let sawScanEnd = false;
  function markScanEnded() {
    sawScanEnd = true;
  }

  // Reconciles once per eligible user: collapsing the source to an id keeps
  // unrelated profile updates from re-firing it, and re-arms if the scope
  // shows up later.
  watch(
    () =>
      authStore.user?.oauth_scopes.includes("tasks.run")
        ? authStore.user.id
        : null,
    (userId) => {
      if (userId === null) return;
      sawScanEnd = false;
      reconcileWithRunningScan();
    },
    { immediate: true },
  );

  function reconcileWithRunningScan() {
    taskApi
      .getTaskStatus()
      .then(({ data }) => {
        // A terminal event that landed while the request was in flight means
        // the job we asked about is already over; don't resurrect it. Same for
        // stats already streaming in, which are fresher than the job's meta.
        if (sawScanEnd || scanningStore.scanning) return;
        const running = data.find(
          (task): task is ScanTaskStatusResponse =>
            task.task_type === "scan" && task.status === "started",
        );
        if (!running) return;
        scanningStore.setScanning(true);
        // The per-platform live log only ever lived in the originating tab's
        // memory, so the panel list fills in from the next platform onward.
        // `meta` is typed as required but this is a JSON boundary: a missing
        // snapshot just means no counters yet, not "no scan".
        if (running.meta?.scan_stats)
          scanningStore.setScanStats(running.meta.scan_stats);
      })
      .catch((error) => console.error(error));
  }
}
