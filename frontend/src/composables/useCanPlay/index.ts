// useCanPlay: reactive "can this ROM be played in the browser?" check.
// Keeps the card overlay, the play menu and the details-header CTA in agreement.
//
// "Playable" means an in-browser engine can boot the ROM's file, or a streaming
// container serves its platform.
// The individual flags let the play action pick the right route.
import { storeToRefs } from "pinia";
import { computed, type ComputedRef } from "vue";
import { useAppLaunch } from "@/composables/useAppLaunch";
import { useCan } from "@/composables/useCan";
import { useStreamingStore } from "@/islands/streaming/store";
import storeConfig from "@/stores/config";
import storeHeartbeat from "@/stores/heartbeat";
import type { SimpleRom } from "@/stores/roms";
import {
  hasJsDosBundle,
  hasParchmentStory,
  isEasyRpgEmulationSupported,
  isEasyRpgGame,
  isEJSEmulationSupported,
  isHtml5Game,
  isHtml5Supported,
  isJsDosEmulationSupported,
  isParchmentEmulationSupported,
  isPico8EmulationSupported,
  isPico8Rom,
  isRuffleEmulationSupported,
} from "@/utils";

export function useCanPlay(getRom: () => SimpleRom | null | undefined): {
  canPlay: ComputedRef<boolean>;
  canPlayEJS: ComputedRef<boolean>;
  canPlayJsDos: ComputedRef<boolean>;
  canPlayPico8: ComputedRef<boolean>;
  canPlayEasyRpg: ComputedRef<boolean>;
  canPlayParchment: ComputedRef<boolean>;
  canPlayHtml5: ComputedRef<boolean>;
  canPlayRuffle: ComputedRef<boolean>;
  canReachStream: ComputedRef<boolean>;
  canPlayStream: ComputedRef<boolean>;
  canPlayInApp: ComputedRef<boolean>;
} {
  const heartbeatStore = storeHeartbeat();
  const configStore = storeConfig();
  const streamingStore = useStreamingStore();
  const { value: heartbeat } = storeToRefs(heartbeatStore);
  const { enabled: appLaunchEnabled } = useAppLaunch();

  // The emulation read grant covers every in-browser engine.
  const canPlayInBrowser = useCan("rom.play");
  const supportedBy = (check: typeof isEJSEmulationSupported) =>
    computed(() => {
      const rom = getRom();
      if (!canPlayInBrowser.value || !rom?.has_file_on_disk) return false;
      return check(rom.platform_slug, heartbeat.value, configStore.config);
    });

  const canPlayEJS = supportedBy(isEJSEmulationSupported);

  // js-dos boots only its own `.jsdos` bundle, so the platform alone would
  // offer Play on files the player panics on.
  const onJsDosPlatform = supportedBy(isJsDosEmulationSupported);
  const canPlayJsDos = computed(
    () => onJsDosPlatform.value && hasJsDosBundle(getRom()),
  );

  const onPico8Platform = supportedBy(isPico8EmulationSupported);
  const canPlayPico8 = computed(
    () => onPico8Platform.value && isPico8Rom(getRom()),
  );

  const onEasyRpgPlatform = supportedBy(isEasyRpgEmulationSupported);
  const canPlayEasyRpg = computed(
    () => onEasyRpgPlatform.value && isEasyRpgGame(getRom()),
  );

  const onParchmentPlatform = supportedBy(isParchmentEmulationSupported);
  const canPlayParchment = computed(
    () => onParchmentPlatform.value && hasParchmentStory(getRom()),
  );

  const onHtml5Platform = supportedBy(isHtml5Supported);
  const canPlayHtml5 = computed(
    () => onHtml5Platform.value && isHtml5Game(getRom()),
  );

  // The browser platform holds both Flash and HTML5 games, and Ruffle can't run a page.
  const onRufflePlatform = supportedBy(isRuffleEmulationSupported);
  const canPlayRuffle = computed(
    () => onRufflePlatform.value && !isHtml5Game(getRom()),
  );

  // The broker is handed the ROM file, so a physical game or one missing
  // from the filesystem has nothing to stream any more than it has to boot.
  // Reaching the stream is enough to join one; starting one takes a grant.
  const canReachStream = computed(() => {
    const rom = getRom();
    if (!rom?.has_file_on_disk) return false;
    return streamingStore.containerForPlatform(rom.platform_slug) !== null;
  });
  const canStartStream = useCan("stream.start");
  const canPlayStream = computed(
    () => canReachStream.value && canStartStream.value,
  );

  // Left out of `canPlay`: nothing confirms an app is there to take the link.
  const canPlayInApp = computed(
    () => appLaunchEnabled.value && Boolean(getRom()?.has_file_on_disk),
  );

  const canPlay = computed(
    () =>
      canPlayEJS.value ||
      canPlayJsDos.value ||
      canPlayPico8.value ||
      canPlayEasyRpg.value ||
      canPlayParchment.value ||
      canPlayHtml5.value ||
      canPlayRuffle.value ||
      canPlayStream.value,
  );

  return {
    canPlay,
    canPlayEJS,
    canPlayJsDos,
    canPlayPico8,
    canPlayEasyRpg,
    canPlayParchment,
    canPlayHtml5,
    canPlayRuffle,
    canReachStream,
    canPlayStream,
    canPlayInApp,
  };
}
