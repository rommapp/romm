// useCanPlay: reactive "can this ROM be played in the browser?" check.
// Keeps the card overlay, the play menu and the details-header CTA in agreement.
//
// "Playable" means an in-browser engine can boot the ROM's file, or a streaming
// container serves its platform.
// The individual flags let the play action pick the right route.
import { storeToRefs } from "pinia";
import { computed, type ComputedRef } from "vue";
import { useCan } from "@/app/composables/useCan";
import { useAppLaunch } from "@/app/game-actions/useAppLaunch";
import { useStreamingStore } from "@/app/islands/streaming/store";
import storeConfig from "@/app/stores/config";
import storeHeartbeat from "@/app/stores/heartbeat";
import type { SimpleRom } from "@/app/stores/roms";
import {
  hasJsDosBundle,
  hasParchmentStory,
  isEasyRpgEmulationSupported,
  isEasyRpgGame,
  isEJSEmulationSupported,
  isJsDosEmulationSupported,
  isParchmentEmulationSupported,
  isPico8EmulationSupported,
  isPico8Rom,
  isRuffleEmulationSupported,
} from "@/app/utils";

export function useCanPlay(getRom: () => SimpleRom | null | undefined): {
  canPlay: ComputedRef<boolean>;
  canPlayEJS: ComputedRef<boolean>;
  canPlayJsDos: ComputedRef<boolean>;
  canPlayPico8: ComputedRef<boolean>;
  canPlayEasyRpg: ComputedRef<boolean>;
  canPlayParchment: ComputedRef<boolean>;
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
  const canPlayRuffle = supportedBy(isRuffleEmulationSupported);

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
    canPlayRuffle,
    canReachStream,
    canPlayStream,
    canPlayInApp,
  };
}
