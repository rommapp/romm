<script setup lang="ts">
// Layout: three columns:
//   1. Hero: cover + title + Play CTA + back links.
//   2. Resume: tabs (Saves/States), big <AssetPreview> of the selected
//      asset, and an <AssetStrip> below to swap between options inline.
//   3. Setup: disc / core / firmware + fullscreen + clear-cache.
import { until, useEventListener } from "@vueuse/core";
import type { Emitter } from "mitt";
import {
  computed,
  defineAsyncComponent,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteLeave, useRoute } from "vue-router";
import type {
  FirmwareSchema,
  SaveSchema,
  SnapshotSchema,
  StateSchema,
} from "@/__generated__";
import AssetPreview from "@/components/Player/AssetPreview.vue";
import AssetList from "@/components/shared/AssetList.vue";
import AssetStrip from "@/components/shared/AssetStrip.vue";
import DocsLink from "@/components/shared/DocsLink.vue";
import GameCover from "@/components/shared/GameCover.vue";
import { useActivityPresence } from "@/composables/useActivityPresence";
import { useCoverArt } from "@/composables/useCoverArt";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { useFullscreenFallback } from "@/composables/useFullscreenFallback";
import { useFullscreenPref } from "@/composables/useFullscreenPref";
import {
  hasSharedArrayBuffer,
  useIsolatedLaunch,
} from "@/composables/useIsolatedLaunch";
import { usePlayFocus } from "@/composables/usePlayFocus";
import { usePlaySession } from "@/composables/usePlaySession";
import { usePlayerExit } from "@/composables/usePlayerExit";
import { usePlayerHero } from "@/composables/usePlayerHero";
import { usePlayerNav } from "@/composables/usePlayerNav";
import { useSaveStateTabs } from "@/composables/useSaveStateTabs";
import { useSnackbar } from "@/composables/useSnackbar";
import { usePlayingWhile, useStageActive } from "@/composables/useStageActive";
import { useUnloadGuard } from "@/composables/useUnloadGuard";
import {
  userStorage,
  useUserLocalStorage,
} from "@/composables/useUserLocalStorage";
import type { SaveChoice } from "@/islands/netplay/saves";
import snapshotApi from "@/islands/snapshots/api";
import {
  AUTO_STATE_SLOT,
  ownChannel as findOwnChannel,
  ownChannelLabels,
} from "@/islands/snapshots/utils";
import {
  RAlert,
  RButton,
  RCard,
  RIcon,
  RSelect,
  RSegmentedControl,
  RSpinner,
  RSwitch,
  RTextField,
} from "@/lib";
import firmwareApi from "@/services/api/firmware";
import romApi from "@/services/api/rom";
import { AUTOSAVE_SLOT, SAVE_SLOT_MAX_LENGTH } from "@/services/api/save";
import storeAuth from "@/stores/auth";
import storeConfig from "@/stores/config";
import storeHeartbeat from "@/stores/heartbeat";
import type { DetailedRom } from "@/stores/roms";
import type { Events } from "@/types/emitter";
import {
  areThreadsRequiredForEJSCore,
  formatRelativeDate,
  getSupportedEJSCores,
  isNightlyOnlyEJSCore,
} from "@/utils";
import { emulatorKey, isCoreCompatible, type AssetType } from "@/utils/assets";
import {
  resolveBezelHost,
  resolveStoredBezelVisible,
} from "@/utils/playerBezel";
import {
  ALL_DISCS,
  bootFileIds,
  bootableFiles,
  offersAllDiscs,
  rememberDisc,
  resolveRememberedDisc,
  selectableDiscFiles,
  type DiscSelection,
} from "@/utils/playerDisc";
import { resolveInitialFirmware } from "@/utils/playerFirmware";
import { loadEmulatorJSShaders } from "@/utils/playerShaders";
import { suppressVirtualGamepadZoneTouch } from "@/utils/playerTouchGuard";
import {
  chosenSlot,
  existingSlot,
  isNewSlotChoice,
  isSlotChoice,
  preferredSlot,
  slotChoiceKey,
  slotChoiceTitle,
  slotChoices,
  slotForChannel,
  slotForSave,
  type SlotChoice,
} from "@/utils/saveSlots";
import { cachedBrowserDeviceId } from "@/utils/saveSync/browserDevice";
import { isJsResource, loadScript } from "@/utils/scriptLoader";
import { exitEmulatorOnce } from "@/views/Player/emulatorJSRuntime";
import { rememberCore, resolveRememberedCore } from "./coreStorage";
import {
  isLaunchIntent,
  launchIntentFor,
  resolveLaunchIntent,
  type LaunchIntent,
} from "./launchIntent";
import {
  defaultResumeSelection,
  newerThanPick,
  pickSave,
  pickState,
  type ResumeSelection,
} from "./resumeSelection";

const loadPlayer = () => import("@/components/Player/EmulatorJSPlayer.vue");
const Player = defineAsyncComponent(loadPlayer);
const OnlinePlay = defineAsyncComponent(
  () => import("@/islands/netplay/components/OnlinePlay.vue"),
);

const { t } = useI18n();
const snackbar = useSnackbar();
const emitter = inject<Emitter<Events>>("emitter");
const authStore = storeAuth();
const configStore = storeConfig();
const heartbeatStore = storeHeartbeat();
const { fullscreenOnPlay } = useFullscreenPref();
useFullscreenFallback();
const playSession = usePlaySession();

const rom = ref<DetailedRom | null>(null);
const firmwareOptions = ref<FirmwareSchema[]>([]);
const resume = ref<ResumeSelection>({ save: null, state: null });
const route = useRoute();
const bootSnapshot = ref<SnapshotSchema | null>(null);

const { romId, heroRom, title, platformLabel } = usePlayerHero(rom);
const { romRoute, platformRoute } = usePlayerNav(
  romId,
  () => heroRom.value?.platform_id,
);
const isSavesTabSelected = ref(true);
const selectedDisc = ref<DiscSelection>(null);
const selectedCore = ref<string | null>(null);
const selectedFirmware = ref<FirmwareSchema | null>(null);
const supportedCores = computed<string[]>(() =>
  rom.value
    ? [
        ...getSupportedEJSCores(
          rom.value.platform_slug,
          heartbeatStore.value.EMULATION,
          configStore.config.EJS_NETPLAY_ENABLED,
        ),
      ]
    : [],
);
const gameRunning = ref(false);
/** Whether this launch runs the build with EmulatorJS's own video netplay. */
const videoNetplay = ref(false);
const onlineRunning = ref(false);
const inGame = computed(() => gameRunning.value || onlineRunning.value);
// Threaded cores need SharedArrayBuffer, so their launch may first have to
// reload the view into a cross-origin isolated document.
const {
  intent: storedIntent,
  relaunching,
  relaunch: relaunchIsolated,
  keep: keepLaunchIntent,
} = useIsolatedLaunch<LaunchIntent>("ejs", romId, isLaunchIntent);

const playReady = computed(() => !!rom.value && !relaunching.value);
usePlayFocus(".r-ejs__play", playReady, inGame);

// The EmulatorJS loader declares top-level classes, so a document it reached
// cannot host another launch. Tracked from the injection, which a departure
// taken mid-load would otherwise outrun.
let runtimeInjected = false;
const playerRef = ref<{ flushPendingSave: () => Promise<void> } | null>(null);
const exit = usePlayerExit(
  () => runtimeInjected,
  async () => {
    // The flush also uninstalls the player's auto-save sync, which is what
    // keeps its own `beforeunload` handler from prompting on the way out.
    await playerRef.value?.flushPendingSave();
    endSession();
  },
);

// A departure while a game runs is deliberate, so the unload prompt stays
// quiet for the full navigation it turns into.
useUnloadGuard(() => gameRunning.value && !exit.departing.value);
useStageActive(inGame);
usePlayingWhile(gameRunning);
onBeforeRouteLeave(exit.guard);

// Stage-scoped so the non-passive listener never taxes touches elsewhere.
const stageRef = ref<HTMLElement | null>(null);
useEventListener(stageRef, "touchstart", suppressVirtualGamepadZoneTouch, {
  passive: false,
});

const presence = useActivityPresence(() => rom.value?.id);

function endSession() {
  playSession.flush();
  presence.stop();
}
// A full navigation out of the view unmounts nothing, so the session also
// closes on the way out and, for a tab close, on pagehide. Both are
// idempotent, so no path records the session twice.
useEventListener(window, "pagehide", endSession);

declare global {
  interface Navigator {
    keyboard: {
      lock: (keys: string[]) => Promise<void>;
      unlock: () => void;
    };
  }
}

const {
  tabs: assetTabs,
  stateCount,
  compatibleStates,
  allStatesCompatible,
  stateDisabledReason,
} = useSaveStateTabs(
  () => rom.value?.user_saves ?? [],
  () => rom.value?.user_states ?? [],
  selectedCore,
);

const bootableRomFiles = computed(() => bootableFiles(rom.value?.files ?? []));

const discItems = computed<{ title: string; value: DiscSelection }[]>(() => [
  ...(offersAllDiscs(bootableRomFiles.value)
    ? [{ title: t("play.all-discs"), value: ALL_DISCS as DiscSelection }]
    : []),
  ...selectableDiscFiles(rom.value?.files ?? []).map((f) => ({
    title: f.file_name,
    value: f.id,
  })),
]);

const bootRomFileIds = computed(() =>
  bootFileIds(selectedDisc.value, rom.value?.files ?? []),
);

// The hero cover is the shared GameCover (same component as gallery +
// details). We keep a lightweight `useCoverArt` here only to know whether
// the active style is alt-art, so the purple glow can be dropped for a
// floating disc / cartridge / mix image. The launch flourish is triggered
// imperatively on the GameCover via `coverRef`, see onPlay.
const art = useCoverArt(() => heroRom.value, { context: "player" });
const heroIsAlt = computed(
  () =>
    art.style.value !== "cover_path" &&
    !!(art.coverUrl.value ?? art.fallbackUrl.value),
);
const coverRef = ref<InstanceType<typeof GameCover> | null>(null);

// Bezel drawn around the running game: a media folder file, or otherwise the scraped one.
const bezelUrl = computed(() => rom.value?.media_urls.bezel ?? null);

// Per-game bezel visibility. Bezels default on, but a bad / misaligned one can
// obscure the game, so the user can hide it for this game (persisted). Keyed by
// the route param so it binds before `rom` resolves; stored as the compact "0"
// hidden / "1" shown marker (anything else fails safe to shown), and defaults
// are not written so merely opening a game leaves storage untouched.
const showBezel = useUserLocalStorage(`player:${romId}:bezel`, true, {
  writeDefaults: false,
  serializer: {
    read: resolveStoredBezelVisible,
    write: (visible) => (visible ? "1" : "0"),
  },
});

// When EmulatorJS enters fullscreen it promotes its own `#game` container to
// the top layer, so a bezel that is merely a sibling would disappear. Track
// that container here and teleport the bezel into it while fullscreen (#3939).
const bezelHost = ref<HTMLElement | null>(null);
useEventListener(document, "fullscreenchange", () => {
  bezelHost.value = resolveBezelHost(document.fullscreenElement);
});

// Input-only online play where the platform has a core for it, and otherwise the
// video netplay of EmulatorJS's nightly build.
const hasOnlineCore = computed(() => {
  const { ROLLBACK_CORES, LINK_CORES } = heartbeatStore.value.EMULATION;
  const slug = rom.value?.platform_slug.toLowerCase() ?? "";
  return [ROLLBACK_CORES, LINK_CORES].some((cores) => cores[slug]?.length);
});
const onlineOpen = ref(false);
const onlineMounted = ref(false);

function onPlayOnline() {
  if (!hasOnlineCore.value) {
    void onPlay({ video: true });
    return;
  }
  rememberDisc(romId, selectedDisc.value);
  onlineMounted.value = true;
  onlineOpen.value = true;
}

const onlineSave = computed<SaveChoice>(() => {
  // Without a save of its own, a selected state stands for the latest progress.
  const newest = resume.value.state
    ? [...(rom.value?.user_saves ?? [])].sort((a, b) =>
        b.updated_at.localeCompare(a.updated_at),
      )[0]
    : undefined;
  return {
    save: resume.value.save ?? newest ?? null,
    snapshot: bootSnapshot.value,
    slot: saveSlot.value ?? AUTOSAVE_SLOT,
  };
});

async function onPlay({ video = false } = {}) {
  videoNetplay.value = video;
  if (rom.value) {
    rememberCore(romId, rom.value.platform_slug, selectedCore.value);
    rememberDisc(romId, selectedDisc.value);
  }

  // Threaded cores need SharedArrayBuffer, which only a cross-origin isolated
  // secure context exposes, so the launch may have to reload into one first.
  if (
    selectedCore.value &&
    areThreadsRequiredForEJSCore(selectedCore.value) &&
    !hasSharedArrayBuffer()
  ) {
    if (!relaunchIsolated(currentIntent())) {
      snackbar.error(t("play.https-required"));
    }
    return;
  }

  // Launch flourish on the visible cover (disc drop+spin / cartridge
  // slot-in) before booting, so the insert is seen. Returns 0 for non-
  // physical styles / reduced motion → no delay.
  const insertMs = coverRef.value?.playLoad() ?? 0;
  if (insertMs > 0) {
    await new Promise((resolve) => setTimeout(resolve, insertMs));
  }

  gameRunning.value = true;
  window.EJS_fullscreenOnLoaded = fullscreenOnPlay.value;

  // Only video netplay and the cores 4.2.3 lacks take the nightly build.
  const isNightly =
    video ||
    isNightlyOnlyEJSCore(
      selectedCore.value ?? supportedCores.value[0] ?? "",
      heartbeatStore.value.EMULATION,
    );
  const EMULATORJS_VERSION = isNightly ? "nightly" : "4.2.3";
  const LOCAL_PATH = "/assets/emulatorjs/data";
  const CDN_PATH = `https://cdn.emulatorjs.org/${EMULATORJS_VERSION}/data`;

  async function attemptLoad(path: string) {
    const loaderUrl = `${path}/loader.js`;
    if (!(await isJsResource(loaderUrl))) {
      throw new Error(`Loader at ${loaderUrl} did not return JavaScript`);
    }
    window.EJS_pathtodata = path;
    runtimeInjected = true;
    await loadScript(loaderUrl);
  }

  await loadEmulatorJSShaders();
  try {
    // The loader reads the EJS_* globals and the #game element as it runs, and
    // both only exist once the player has mounted.
    await loadPlayer();
    await until(playerRef).toBeTruthy();
    try {
      await attemptLoad(isNightly ? CDN_PATH : LOCAL_PATH);
    } catch (e) {
      console.warn("[Play] Local loader failed, trying CDN", e);
      await attemptLoad(isNightly ? LOCAL_PATH : CDN_PATH);
    }
  } catch (err) {
    console.error("[Play] Emulator load failure:", err);
    // No emulator booted, so drop back to the config screen instead of
    // leaving the unload guard and the input mute armed.
    gameRunning.value = false;
  }
}

function currentIntent(): LaunchIntent {
  return launchIntentFor({
    resume: resume.value,
    firmware: selectedFirmware.value,
    slot: slotChoice.value,
    customSlot: customSlot.value,
    snapshotId: bootSnapshot.value?.id ?? null,
    video: videoNetplay.value,
  });
}

// What the view had selected before the reload, re-applied over the defaults.
async function applyLaunchIntent(intent: LaunchIntent) {
  const selection = resolveLaunchIntent(intent, {
    saves: rom.value?.user_saves ?? [],
    states: compatibleStates.value,
    firmware: firmwareOptions.value,
  });
  resume.value = selection.resume;
  slotChoice.value = selection.slot;
  customSlot.value = selection.customSlot;
  selectedFirmware.value = selection.firmware;
  isSavesTabSelected.value = !resume.value.state;
  if (selection.snapshotId != null) {
    bootSnapshot.value = await fetchSnapshot(selection.snapshotId);
  }
}

function ownChannel(id: string | null | undefined) {
  return findOwnChannel(rom.value?.user_channels, id);
}

// A save in a channel or a slot fixes where the session writes, and it stays
// put for the session even when a state later displaces the save.
function selectSave(save: SaveSchema) {
  resume.value = pickSave(save);
  const channel = ownChannel(save.channel_id);
  slotChoice.value = channel
    ? slotForChannel(channel.label)
    : slotForSave(save, slotChoice.value);
  isSavesTabSelected.value = true;
  if (save.id !== bootSnapshot.value?.save?.id) bootSnapshot.value = null;
}

// The departure uploads the running game's progress before the pick replaces
// the selection the session writes under.
function reloadWithSave(save: SaveSchema) {
  void exit.reload(() => {
    selectSave(save);
    keepLaunchIntent(currentIntent());
  });
}

function unselectSave() {
  resume.value = { ...resume.value, save: null };
}

function inBank(snapshot: SnapshotSchema | null, stateId: number): boolean {
  return Object.values(snapshot?.states ?? {}).some((slots) =>
    Object.values(slots).some((state) => state.id === stateId),
  );
}

function selectState(state: StateSchema) {
  resume.value = pickState(state);
  isSavesTabSelected.value = false;
  if (!inBank(bootSnapshot.value, state.id)) bootSnapshot.value = null;
}

async function fetchSnapshot(id: number): Promise<SnapshotSchema | null> {
  try {
    const { data } = await snapshotApi.getSnapshot({ id });
    return ownChannel(data.channel_id) ? data : null;
  } catch (error) {
    console.error("[Play] Could not read the snapshot:", error);
    return null;
  }
}

/**
 * The bank state a snapshot boots: the one asked for, or else the auto state of
 * a core this player runs, the core already selected first.
 */
function bootState(
  snapshot: SnapshotSchema,
  stateId: number | null,
): { core: string; state: StateSchema } | null {
  const runnable = [selectedCore.value, ...supportedCores.value].filter(
    (core): core is string => !!core,
  );
  const states = rom.value?.user_states ?? [];
  for (const core of runnable) {
    const bankCore = Object.keys(snapshot.states).find(
      (key) => emulatorKey(key) === emulatorKey(core),
    );
    if (!bankCore) continue;
    const slots = snapshot.states[bankCore]!;
    const wanted =
      stateId != null
        ? Object.values(slots).find((entry) => entry.id === stateId)
        : slots[AUTO_STATE_SLOT];
    const state = wanted && states.find((s) => s.id === wanted.id);
    if (state) return { core, state };
  }
  return null;
}

/** Selects what a snapshot holds, preferring its auto state to its raw save. */
async function bootFromSnapshot(snapshotId: number, stateId: number | null) {
  const snapshot = await fetchSnapshot(snapshotId);
  if (!snapshot) {
    snackbar.error(t("play.snapshot-unavailable"));
    return;
  }
  const picked = bootState(snapshot, stateId);
  const save = rom.value?.user_saves.find((s) => s.id === snapshot.save?.id);
  bootSnapshot.value = snapshot;
  if (picked) {
    selectedCore.value = picked.core;
    selectState(picked.state);
  } else if (save) {
    selectSave(save);
  }
  const channel = ownChannel(snapshot.channel_id);
  if (channel) slotChoice.value = slotForChannel(channel.label);
}

function queryId(value: unknown): number | null {
  const id = Number(Array.isArray(value) ? value[0] : value);
  return Number.isInteger(id) && id > 0 ? id : null;
}

/** The channel a booted snapshot rewinds when the session saves, if it is not the current. */
const rewoundChannel = computed(() => {
  const snapshot = bootSnapshot.value;
  const channel = ownChannel(snapshot?.channel_id);
  return snapshot && channel && channel.current_snapshot_id !== snapshot.id
    ? channel.label
    : null;
});

function unselectState() {
  resume.value = { ...resume.value, state: null };
}

useEmitterEvent("saveSelected", selectSave);
useEmitterEvent("stateSelected", selectState);

watch(selectedCore, (newSelectedCore) => {
  const armed = resume.value.state;
  if (armed && !isCoreCompatible(armed, newSelectedCore)) unselectState();
});

function thisDeviceId(): string | null {
  const userId = authStore.user?.id;
  return userId == null ? null : cachedBrowserDeviceId(userId);
}

onMounted(async () => {
  const romResponse = await romApi.getRom({
    romId,
  });
  rom.value = romResponse.data;

  // Firmware whose file is gone can't be served, so it isn't a BIOS choice.
  const firmwareResponse = await firmwareApi.getFirmware({
    platformId: romResponse.data.platform_id,
    missing: false,
  });
  firmwareOptions.value = firmwareResponse.data;

  const platformSlug = rom.value.platform_slug;

  // compatibleStates filters on selectedCore, so resolve the core first.
  selectedCore.value = resolveRememberedCore(
    rom.value.id,
    platformSlug,
    supportedCores.value,
    configStore.getEJSDefaultCore(platformSlug),
  );

  resume.value = defaultResumeSelection(
    rom.value.user_saves,
    compatibleStates.value,
    thisDeviceId(),
  );
  slotChoice.value = existingSlot(preferredSlot(rom.value.user_saves));
  isSavesTabSelected.value = !resume.value.state;

  selectedDisc.value = resolveRememberedDisc(
    rom.value.id,
    bootableRomFiles.value,
  );

  const coreOptions = configStore.getEJSCoreOptions(selectedCore.value);
  const storedBiosID = userStorage.getItem(`player:${platformSlug}:bios_id`);

  selectedFirmware.value = resolveInitialFirmware({
    options: firmwareOptions.value,
    storedBiosId: storedBiosID,
    configBiosFile: coreOptions["bios_file"],
  });

  if (storedIntent) {
    await applyLaunchIntent(storedIntent);
    await nextTick();
    void onPlay({ video: storedIntent.video });
    return;
  }

  const snapshotId = queryId(route.query.snapshot);
  if (snapshotId != null) {
    await bootFromSnapshot(snapshotId, queryId(route.query.state));
  }
});

// Drive the live-activity lifecycle off the deterministic running state:
// announce on enter, clear + stop heartbeats on exit.
watch(inGame, (running, prev) => {
  if (running && !prev) {
    if (rom.value) playSession.start(rom.value);
    presence.start();
  }
  if (prev && !running) endSession();
});

// Y toggles the saves/states tab, view-local binding wired through
// the `gamepad:buttondown` window event dispatched by useGamepad.
function onGamepadButton(e: CustomEvent<{ name?: string }>) {
  if (e.detail?.name !== "y") return;
  if (inGame.value || onlineOpen.value) return;
  setAssetTab(activeAssetTab.value === "save" ? "state" : "save");
}
useEventListener(window, "gamepad:buttondown", onGamepadButton);

if ("keyboard" in navigator) {
  useEventListener(document, "fullscreenchange", () => {
    if (document.fullscreenElement) {
      navigator.keyboard
        .lock(["Escape", "Tab", "AltLeft", "ControlLeft", "MetaLeft"])
        .catch(() => {});
    } else {
      navigator.keyboard.unlock();
    }
  });
}

onBeforeUnmount(() => {
  // Leaving the player (back nav / route change) ends the session even if
  // the user never exited the game to the config screen first. flush() is
  // idempotent, so an exit that already flushed via the watch is a no-op.
  endSession();
  exitEmulatorOnce();
});

function openCacheDialog() {
  emitter?.emit("openEmulatorJSCacheDialog", null);
}

const activeAssetTab = computed<AssetType>(() =>
  isSavesTabSelected.value ? "save" : "state",
);

function setAssetTab(id: AssetType) {
  isSavesTabSelected.value = id === "save";
}

function pickAsset(asset: SaveSchema | StateSchema) {
  if (isSavesTabSelected.value) selectSave(asset as SaveSchema);
  else selectState(asset as StateSchema);
}

function clearSelectedAsset() {
  if (isSavesTabSelected.value) unselectSave();
  else unselectState();
}

const activeAssets = computed<(SaveSchema | StateSchema)[]>(() =>
  isSavesTabSelected.value
    ? (rom.value?.user_saves ?? [])
    : (rom.value?.user_states ?? []),
);
const stripCount = computed(() => {
  if (isSavesTabSelected.value || allStatesCompatible.value) {
    return String(activeAssets.value.length);
  }
  return t("play.compatible-of-total", {
    compatible: compatibleStates.value.length,
    total: stateCount.value,
  });
});

const selectedAsset = computed<SaveSchema | StateSchema | null>(() =>
  isSavesTabSelected.value ? resume.value.save : resume.value.state,
);
const selectedAssetId = computed(() => selectedAsset.value?.id ?? null);
// Both tabs share the title-over-content rhythm, so the view owns the titles.
const previewTitle = computed(() => {
  if (!isSavesTabSelected.value) return t("play.resume-from-state");
  return resume.value.state
    ? t("play.save-progress-to")
    : t("play.resume-from-save");
});

// Booting anything but the latest progress would roll it back (#4278).
const newerAsset = computed(() =>
  newerThanPick(
    rom.value?.user_saves ?? [],
    compatibleStates.value,
    resume.value,
    thisDeviceId(),
  ),
);
function bootFromNewer() {
  if (!newerAsset.value) return;
  if (newerAsset.value.kind === "save") selectSave(newerAsset.value.asset);
  else selectState(newerAsset.value.asset);
}

// Slot for saves the session creates. A bound save with a slot fixes it; a
// slot-less legacy save stays as an archive and progress goes to the pick.
const slotChoice = ref<SlotChoice>(existingSlot(AUTOSAVE_SLOT));
const customSlot = ref("");
const channelLabels = computed(() =>
  ownChannelLabels(rom.value?.user_channels ?? []),
);
const boundSlot = computed(
  () =>
    ownChannel(bootSnapshot.value?.channel_id)?.label ||
    ownChannel(resume.value.save?.channel_id)?.label ||
    resume.value.save?.slot ||
    null,
);
const slotItems = computed(() =>
  slotChoices(rom.value?.user_saves ?? [], Object.values(channelLabels.value)),
);
function onSlotChoice(value: unknown) {
  if (isSlotChoice(value)) slotChoice.value = value;
}
const saveSlot = computed(() => chosenSlot(slotChoice.value, customSlot.value));
</script>

<template>
  <section v-if="heroRom" class="r-ejs" :class="{ 'r-ejs--config': !inGame }">
    <!-- Pre-game configuration -->
    <div v-if="!inGame" class="r-ejs__config">
      <!-- Hero: cover + title + Play CTA -->
      <RCard class="r-ejs__panel r-ejs__hero" variant="flat">
        <div
          class="r-ejs__cover"
          :class="{ 'r-ejs__cover--alt-art': heroIsAlt }"
        >
          <GameCover
            ref="coverRef"
            class="r-ejs__cover-box"
            :rom="heroRom"
            :title="title"
            :identified="heroRom?.is_identified ?? true"
            :morph-id="romId"
            style-context="player"
            morph-static
            hover-motion
          />
          <div class="r-ejs__cover-glow" aria-hidden="true" />
        </div>
        <div class="r-ejs__title-block">
          <h1 class="r-ejs__title">{{ title }}</h1>
          <p class="r-ejs__subtitle">{{ platformLabel }}</p>
        </div>
        <RButton
          size="x-large"
          variant="flat"
          color="primary"
          block
          prepend-icon="mdi-play"
          class="r-ejs__play"
          :loading="!playReady"
          :disabled="!playReady"
          @click="onPlay()"
        >
          {{ t("play.play") }}
        </RButton>
        <RButton
          v-if="configStore.config.EJS_NETPLAY_ENABLED"
          size="large"
          variant="outlined"
          block
          prepend-icon="mdi-account-group"
          class="r-ejs__online"
          :disabled="!playReady"
          @click="onPlayOnline"
        >
          {{ t("netplay.play-online") }}
        </RButton>
        <div class="r-ejs__hero-links">
          <RButton
            variant="text"
            size="small"
            prepend-icon="mdi-arrow-left"
            :to="romRoute"
          >
            {{ t("play.back-to-game-details") }}
          </RButton>
          <RButton
            variant="text"
            size="small"
            prepend-icon="mdi-view-grid-outline"
            :to="platformRoute"
            :disabled="!platformRoute"
          >
            {{ t("play.back-to-gallery") }}
          </RButton>
        </div>
      </RCard>

      <!-- Resume: tabs, then preview over the saves list, or the states grid
           beside the preview on wide screens. -->
      <RCard class="r-ejs__panel r-ejs__resume" variant="flat">
        <div class="r-ejs__panel-head">
          <RSegmentedControl
            variant="tab"
            :model-value="activeAssetTab"
            :items="assetTabs"
            :aria-label="t('rom.load-save-or-state')"
            @update:model-value="setAssetTab"
          />
        </div>

        <div
          class="r-ejs__resume-body"
          :class="{ 'r-ejs__resume-body--split': !isSavesTabSelected }"
        >
          <div class="r-ejs__resume-side">
            <div class="r-ejs__strip-label">
              <span>{{ previewTitle }}</span>
            </div>
            <div class="r-ejs__resume-side-body">
              <AssetPreview
                :asset="selectedAsset"
                :type="activeAssetTab"
                :show-heading="false"
                :state-armed="!!resume.state"
                @clear="clearSelectedAsset"
              />
              <RAlert
                v-if="rewoundChannel"
                type="info"
                density="compact"
                :text="t('play.snapshot-rewinds', { channel: rewoundChannel })"
              />
              <RAlert
                v-else-if="newerAsset"
                type="warning"
                density="compact"
                :text="
                  t(
                    newerAsset.kind === 'save'
                      ? 'play.newer-save-warning'
                      : 'play.newer-state-warning',
                    { time: formatRelativeDate(newerAsset.asset.updated_at) },
                  )
                "
              >
                <template #actions>
                  <RButton
                    variant="outlined"
                    size="small"
                    @click="bootFromNewer"
                  >
                    {{
                      newerAsset.kind === "save"
                        ? t("play.boot-from-save")
                        : t("play.boot-from-state")
                    }}
                  </RButton>
                </template>
              </RAlert>

              <div v-if="isSavesTabSelected" class="r-ejs__slot">
                <div class="r-ejs__slot-row">
                  <RSelect
                    :model-value="slotChoice"
                    :disabled="!!boundSlot"
                    variant="outlined"
                    density="compact"
                    prefix-label="inline"
                    hide-details
                    :items="slotItems"
                    :item-title="slotChoiceTitle"
                    :item-value="slotChoiceKey"
                    return-object
                    :divider-after="isNewSlotChoice"
                    @update:model-value="onSlotChoice"
                  >
                    <template #prefix-label>
                      <RIcon icon="mdi-content-save-all-outline" size="14" />
                      {{ t("play.slot") }}
                    </template>
                    <template #append-label>
                      <span class="r-ejs__slot-docs-space" />
                    </template>
                  </RSelect>
                  <DocsLink
                    class="r-ejs__slot-docs"
                    docs="save-slots"
                    :topic="t('play.slot')"
                  />
                </div>
                <RTextField
                  v-if="!boundSlot && slotChoice.kind === 'new'"
                  v-model="customSlot"
                  variant="outlined"
                  density="compact"
                  prefix-label="inline"
                  hide-details
                  :maxlength="SAVE_SLOT_MAX_LENGTH"
                  :label="t('play.slot-name')"
                  :placeholder="AUTOSAVE_SLOT"
                />
              </div>
            </div>
          </div>

          <div class="r-ejs__resume-main">
            <div class="r-ejs__strip-label" aria-hidden="true">
              <span>{{
                activeAssetTab === "save"
                  ? t("play.all-saves")
                  : t("play.all-states")
              }}</span>
              <span class="r-ejs__strip-count">{{ stripCount }}</span>
            </div>

            <!-- Saves as slot rows, states as a grid grouped by core. The
               wrapper owns the only scroll on the screen. -->
            <div class="r-ejs__assets">
              <AssetList
                v-if="activeAssetTab === 'save'"
                :assets="activeAssets"
                type="save"
                :selected-id="selectedAssetId"
                :scrollable="false"
                :channel-labels="channelLabels"
                @select="pickAsset"
              />
              <AssetStrip
                v-else
                :assets="activeAssets"
                type="state"
                :selected-id="selectedAssetId"
                :disabled-reason="stateDisabledReason"
                layout="flow"
                group-by="emulator"
                @select="pickAsset"
              />
            </div>
          </div>
        </div>
      </RCard>

      <!-- Setup: disc / core / firmware / fullscreen / clear cache -->
      <RCard class="r-ejs__panel r-ejs__setup" variant="flat">
        <div class="r-ejs__panel-head r-ejs__panel-head--label">
          <RIcon icon="mdi-cog-outline" size="14" />
          <span>{{ t("common.settings") }}</span>
        </div>
        <div class="r-ejs__setup-body">
          <RSelect
            v-if="bootableRomFiles.length > 1"
            v-model="selectedDisc"
            variant="outlined"
            density="comfortable"
            prepend-inner-icon="mdi-disc"
            hide-details
            :label="t('rom.file')"
            :items="discItems"
          />
          <RSelect
            v-if="supportedCores.length > 1"
            v-model="selectedCore"
            variant="outlined"
            density="comfortable"
            prepend-inner-icon="mdi-chip"
            clearable
            hide-details
            :label="t('common.core')"
            :items="supportedCores.map((c) => ({ title: c, value: c }))"
          />
          <RSelect
            v-if="firmwareOptions.length > 0"
            v-model="selectedFirmware"
            variant="outlined"
            density="comfortable"
            prepend-inner-icon="mdi-memory"
            clearable
            hide-details
            :label="t('common.firmware')"
            :items="firmwareOptions"
            item-title="file_name"
            item-value="id"
            return-object
          />
          <RSwitch v-model="fullscreenOnPlay" :label="t('play.full-screen')" />
          <!-- Only offered when this game actually has a bezel, so the user can
               hide a bad / misaligned one that obscures the game (#3939). -->
          <RSwitch
            v-if="bezelUrl"
            v-model="showBezel"
            :label="t('play.show-bezel')"
          />
        </div>
        <div class="r-ejs__setup-foot">
          <RButton
            variant="text"
            size="small"
            color="error"
            prepend-icon="mdi-database-remove"
            @click="openCacheDialog"
          >
            {{ t("play.clear-cache") }}
          </RButton>
        </div>
      </RCard>

      <div class="r-ejs__brand">
        <span>{{ t("play.powered-by") }}</span>
        <img
          src="/assets/emulatorjs/emulatorjs-logotype.svg"
          alt="EmulatorJS"
        />
      </div>
    </div>

    <!-- Running state -->
    <div v-else-if="rom && gameRunning" ref="stageRef" class="r-ejs__stage">
      <Player
        ref="playerRef"
        :rom="rom"
        :state="resume.state"
        :save="resume.save"
        :save-slot="saveSlot"
        :snapshot="bootSnapshot"
        :load-state-label="t('rom.load-save-or-state')"
        :bios="selectedFirmware"
        :firmware="firmwareOptions"
        :core="selectedCore"
        :file-ids="bootRomFileIds"
        :video-netplay="videoNetplay"
        @reload-with-save="reloadWithSave"
      />
      <!-- Bezel overlay drawn around the game canvas. Purely decorative and
           click-through, so pointer events reach the emulator underneath. In
           fullscreen it teleports into the emulator's top-layer container so it
           keeps framing the game; otherwise it renders here over the stage. -->
      <Teleport :to="bezelHost" :disabled="!bezelHost">
        <img
          v-if="bezelUrl && showBezel"
          :src="bezelUrl"
          class="r-ejs__bezel"
          alt=""
          aria-hidden="true"
          draggable="false"
        />
      </Teleport>
    </div>

    <OnlinePlay
      v-if="rom && onlineMounted"
      v-model:open="onlineOpen"
      v-model:running="onlineRunning"
      :rom="rom"
      :core="selectedCore"
      :file-ids="bootRomFileIds"
      :save-choice="onlineSave"
      :state-selected="!!resume.state"
      :bezel-url="showBezel ? bezelUrl : null"
    />
  </section>

  <section v-else class="r-ejs__loading">
    <RSpinner :size="40" :aria-label="t('common.loading')" />
  </section>
</template>

<style scoped>
.r-ejs {
  position: relative;
  min-height: calc(100vh - var(--r-nav-h));
  padding: 32px var(--r-row-pad) 48px;
}

/* Pre-game layout: hero | resume | setup. The resume column owns
   most of the visual weight because the user's primary question is
   "which save/state am I about to resume from?". */
.r-ejs__config {
  display: grid;
  grid-template-columns: minmax(240px, 280px) minmax(0, 1.4fr) minmax(
      220px,
      240px
    );
  gap: 20px;
  max-width: 1280px;
  margin: 0 auto;
  align-items: stretch;
}

/* Shared glass-panel skin: single visual vocabulary across panels. */
.r-ejs__panel {
  background: var(--r-color-bg-elevated) !important;
  border: 1px solid var(--r-color-border) !important;
  border-radius: var(--r-radius-lg) !important;
  backdrop-filter: blur(18px);
  display: flex !important;
  flex-direction: column;
  overflow: hidden;
}

.r-ejs__panel-head {
  padding: 14px 14px 0;
  display: flex;
  justify-content: center;
}
.r-ejs__panel-head--label {
  justify-content: flex-start;
  gap: 8px;
  align-items: center;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  font-size: 11px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg-secondary);
}

/* ── Hero column ─────────────────────────────────────────── */
.r-ejs__hero {
  padding: 16px;
  gap: 12px;
  text-align: center;
}

/* Wrapper: positions the cover + its glow. NOT clipped, so the glow halo
   can bleed beyond the cover (GameCover clips the launch drop itself). */
.r-ejs__cover {
  position: relative;
  width: 100%;
  max-width: 220px;
  margin: 0 auto;
}
.r-ejs__cover-box {
  --r-cover-radius: var(--r-radius-md);
}
/* 2D cover keeps the framed look (drop shadow + hairline ring). */
.r-ejs__cover:not(.r-ejs__cover--alt-art) .r-ejs__cover-box {
  box-shadow:
    0 18px 36px color-mix(in srgb, black 55%, transparent),
    0 0 0 1px var(--r-color-border);
}
.r-ejs__cover-glow {
  position: absolute;
  inset: 12px;
  background: radial-gradient(
    120% 120% at 50% 60%,
    color-mix(in srgb, var(--r-color-brand-primary) 35%, transparent),
    transparent 70%
  );
  filter: blur(30px);
  z-index: -1;
  pointer-events: none;
}
/* Alt-art (disc / cartridge / 3D / mix) floats free, no frame, no glow.
   The glow stays for the procedural placeholder (no cover), which keeps
   `heroIsAlt` false. */
.r-ejs__cover--alt-art .r-ejs__cover-glow {
  display: none;
}

.r-ejs__title-block {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 4px 4px 0;
}
.r-ejs__title {
  margin: 0;
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-bold);
  line-height: 1.2;
}
.r-ejs__subtitle {
  margin: 0;
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg-muted);
}

.r-ejs__online {
  flex-shrink: 0;
}
.r-ejs__play {
  /* On a short viewport the hero scrolls; its button keeps its height. */
  flex-shrink: 0;
  margin-top: 4px;
  font-weight: var(--r-font-weight-semibold) !important;
  letter-spacing: 0.02em;
  box-shadow: 0 10px 24px
    color-mix(in srgb, var(--r-color-brand-primary) 35%, transparent);
}
.r-ejs__hero-links {
  display: flex;
  flex-direction: column;
  gap: 0;
  margin-top: auto;
  padding-top: 6px;
  border-top: 1px solid var(--r-color-border);
}

/* ── Resume column ───────────────────────────────────────── */
.r-ejs__resume {
  min-height: 420px;
}
.r-ejs__resume-body {
  padding: 14px;
  display: flex;
  flex-direction: column;
  /* Between the preview section and the list section when stacked. */
  gap: 20px;
  flex: 1;
  min-height: 0;
}
.r-ejs__resume-side,
.r-ejs__resume-side-body,
.r-ejs__resume-main {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
  min-height: 0;
}
.r-ejs__resume-main {
  flex: 1;
}
/* States on a wide screen: the grid keeps the panel's width and the preview
   column stays fixed. Saves keep the stacked column, their rows are wide.
   Both columns subgrid their title and content rows, keeping the columns'
   own 14px gap, the same title-to-content distance the saves tab has. */
html[data-bp~="md-and-up"] .r-ejs__resume-body--split {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(220px, 280px);
  grid-template-rows: auto minmax(0, 1fr);
  column-gap: 14px;
  row-gap: 14px;
}
html[data-bp~="md-and-up"] .r-ejs__resume-body--split .r-ejs__resume-main,
html[data-bp~="md-and-up"] .r-ejs__resume-body--split .r-ejs__resume-side {
  display: grid;
  grid-template-rows: subgrid;
  grid-row: span 2;
}
html[data-bp~="md-and-up"] .r-ejs__resume-body--split .r-ejs__resume-main {
  order: -1;
}
/* Chrome and Edge below 117 ignore subgrid, so lift each column's label and
   content into the grid itself to keep the two titles on a shared row. */
@supports not (grid-template-rows: subgrid) {
  html[data-bp~="md-and-up"] .r-ejs__resume-body--split .r-ejs__resume-main,
  html[data-bp~="md-and-up"] .r-ejs__resume-body--split .r-ejs__resume-side {
    display: contents;
  }
  html[data-bp~="md-and-up"]
    .r-ejs__resume-body--split
    .r-ejs__resume-main
    > .r-ejs__strip-label {
    grid-area: 1 / 1;
  }
  html[data-bp~="md-and-up"] .r-ejs__resume-body--split .r-ejs__assets {
    grid-area: 2 / 1;
  }
  html[data-bp~="md-and-up"]
    .r-ejs__resume-body--split
    .r-ejs__resume-side
    > .r-ejs__strip-label {
    grid-area: 1 / 2;
  }
  html[data-bp~="md-and-up"]
    .r-ejs__resume-body--split
    .r-ejs__resume-side-body {
    grid-area: 2 / 2;
  }
}
/* Beside the grid the stage can afford the screenshots' own ratio, which
   also gives the empty copy room. */
html[data-bp~="md-and-up"]
  .r-ejs__resume-body--split
  :deep(.r-asset-preview__stage) {
  aspect-ratio: 16 / 9;
}
.r-ejs__slot {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.r-ejs__slot-row {
  position: relative;
}
.r-ejs__slot-docs-space {
  width: 16px;
}
/* Laid over the select's label well: the select is a button, which can't
   hold a link. */
.r-ejs__slot-row > .r-ejs__slot-docs {
  position: absolute;
  top: 50%;
  right: 7px;
  margin-block: -12px;
}
.r-ejs__assets {
  flex: 1;
  min-height: 0;
}
.r-ejs__strip-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 10px;
  font-weight: var(--r-font-weight-semibold);
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--r-color-fg-secondary);
  /* The count chip's height, so a title without one sits on the same row. */
  min-height: 18px;
}
.r-ejs__strip-count {
  display: inline-grid;
  place-items: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  background: var(--r-color-surface);
  border-radius: var(--r-radius-pill);
  font-size: 10px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg-secondary);
}

/* ── Setup column ────────────────────────────────────────── */
.r-ejs__setup-body {
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  flex: 1;
}
.r-ejs__setup-foot {
  border-top: 1px solid var(--r-color-border);
  padding: 6px 10px 10px;
}

/* ── Footer brand ────────────────────────────────────────── */
.r-ejs__brand {
  grid-column: 1 / -1;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-faint);
  font-style: italic;
}
.r-ejs__brand img {
  height: 28px;
  opacity: 0.8;
}

/* ── Running state ───────────────────────────────────────── */
.r-ejs__stage {
  position: fixed;
  inset: var(--r-stage-inset);
  background: var(--r-color-canvas-bg);
  z-index: 1;
}

/* EmulatorJS parks its touch menu button 5px into the corner, which lands
   under the rounded screen corners on phones. */
.r-ejs__stage :deep(.ejs_virtualGamepad_open) {
  top: 10px;
  right: 14px;
  width: var(--r-touch-target);
  height: var(--r-touch-target);
  padding: 10px;
}

/* Scraped bezel framing the running game. Full-height, centred, aspect
   preserved; click-through so it never intercepts emulator input. Sits above
   the game canvas but below the EmulatorJS controls / menus (z-index 9999+),
   so the frame never hides them (matters once teleported into #game while
   fullscreen). */
.r-ejs__bezel {
  position: absolute;
  inset: 0;
  margin: auto;
  height: 100%;
  width: auto;
  max-width: 100%;
  pointer-events: none;
  user-select: none;
  z-index: 2;
}

/* ── Initial ROM fetch ───────────────────────────────────── */
.r-ejs__loading {
  min-height: calc(100vh - var(--r-nav-h));
  display: grid;
  place-items: center;
}

/* ── Viewport fit ────────────────────────────────────────── */
/* Wide and tall enough for the hero column, the pre-game screen fits the
   viewport and only the asset list scrolls. */
html[data-bp~="lg-and-up"][data-bp~="tall"] .r-ejs--config {
  height: calc(100vh - var(--r-nav-h));
  height: calc(100dvh - var(--r-nav-h));
  overflow: hidden;
}
html[data-bp~="lg-and-up"][data-bp~="tall"] .r-ejs__config {
  height: 100%;
  grid-template-rows: minmax(0, 1fr) auto;
}
html[data-bp~="lg-and-up"][data-bp~="tall"] .r-ejs__panel {
  min-height: 0;
}
html[data-bp~="lg-and-up"][data-bp~="tall"] .r-ejs__assets {
  overflow-y: auto;
  /* Keeps the rows off the app-wide scrollbar. */
  padding-right: 10px;
}
/* The hero cannot shrink, so on a short viewport it scrolls instead of clipping. */
html[data-bp~="lg-and-up"][data-bp~="tall"] .r-ejs__hero {
  overflow-y: auto;
}
/* The second button takes the room the cover has to give on such a viewport. */
html[data-bp~="lg-and-up"][data-bp~="tall"]
  .r-ejs__hero:has(.r-ejs__online)
  .r-ejs__cover {
  max-width: clamp(110px, calc((100dvh - 530px) * 2 / 3), 220px);
}

/* ── Responsive ──────────────────────────────────────────── */
html[data-bp~="md-and-down"] .r-ejs__config {
  grid-template-columns: minmax(220px, 260px) minmax(0, 1fr);
}
html[data-bp~="md-and-down"] .r-ejs__setup {
  grid-column: 1 / -1;
}
html[data-bp~="md-and-down"] .r-ejs__setup-body {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
}

html[data-bp~="sm-and-down"] .r-ejs__config {
  grid-template-columns: 1fr;
}
html[data-bp~="sm-and-down"] .r-ejs__hero {
  flex-direction: row;
  flex-wrap: wrap;
  text-align: left;
  align-items: center;
}
html[data-bp~="sm-and-down"] .r-ejs__cover {
  max-width: 130px;
  flex-shrink: 0;
}
html[data-bp~="sm-and-down"] .r-ejs__title-block {
  flex: 1;
}
html[data-bp~="sm-and-down"] .r-ejs__play,
html[data-bp~="sm-and-down"] .r-ejs__online {
  flex: 1 1 100%;
}
html[data-bp~="sm-and-down"] .r-ejs__hero-links {
  flex: 1 1 100%;
  flex-direction: row;
  border-top: 1px solid var(--r-color-border);
  padding-top: 4px;
}
</style>
