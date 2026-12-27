<script setup lang="ts">
import { isAxiosError } from "axios";
import { computed, reactive, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import type {
  ChannelSchema,
  DetailedRomSchema,
  SaveSchema,
  SnapshotSchema,
} from "@/__generated__";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import { useCanPlay } from "@/app/composables/useCanPlay";
import { useConfirm } from "@/app/composables/useConfirm";
import { useFetchState } from "@/app/composables/useFetchState";
import { useIsAlive } from "@/app/composables/useIsAlive";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import snapshotApi, {
  type SnapshotManifest,
} from "@/app/islands/snapshots/api";
import ChannelFan from "@/app/islands/snapshots/components/ChannelFan.vue";
import ChannelLabelDialog, {
  type ChannelLabelSubmit,
  type StartOption,
} from "@/app/islands/snapshots/components/ChannelLabelDialog.vue";
import ChannelTile from "@/app/islands/snapshots/components/ChannelTile.vue";
import ChannelTimeline from "@/app/islands/snapshots/components/ChannelTimeline.vue";
import SnapshotViewer, {
  type ViewerTarget,
} from "@/app/islands/snapshots/components/SnapshotViewer.vue";
import { isHardcoreRefusal } from "@/app/islands/snapshots/session";
import {
  copySaveManifest,
  saveOverTargets,
  forkManifest,
  isBackup,
  restoreManifest,
  stateSlotLabel,
  withoutStateManifest,
} from "@/app/islands/snapshots/utils";
import {
  supportsLanes,
  useStreamingStore,
} from "@/app/islands/streaming/store";
import storeConfig from "@/app/stores/config";
import storeHeartbeat from "@/app/stores/heartbeat";
import { getSupportedEJSCores } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import { playerPath } from "@/app/utils/playerPath";
import { RButton, RSegmentedControl } from "@/lib";
import type { SegmentedControlItem } from "@/lib";

type View = "tiles" | "timeline";

const HISTORY_PAGE = 20;

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    rom: DetailedRomSchema;
    channels: ChannelSchema[];
    /** The viewer's own saves on this ROM, legacy-linked ones and backups. */
    saves: SaveSchema[];
    /** Own channels get the New channel button and the detached list. */
    own?: boolean;
  }>(),
  { own: false },
);

const emit = defineEmits<{
  download: [path: string, name: string];
}>();

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const { refetchRom } = useRomSync();
const router = useRouter();
const configStore = storeConfig();
const heartbeatStore = storeHeartbeat();
const streamingStore = useStreamingStore();
const alive = useIsAlive();

const view = ref<View>("tiles");
const viewItems = computed<SegmentedControlItem<View>[]>(() => [
  {
    id: "tiles",
    icon: "mdi-view-grid-outline",
    ariaLabel: t("channels.view-tiles"),
    title: t("channels.view-tiles"),
  },
  {
    id: "timeline",
    icon: "mdi-source-branch",
    ariaLabel: t("channels.view-timeline"),
    title: t("channels.view-timeline"),
  },
]);

/** Saves an older client filed under a channel by slot, with no snapshot. */
const legacySaves = computed(() => {
  const held = new Set(props.rom.snapshot_save_ids);
  const byChannel: Record<string, SaveSchema[]> = {};
  for (const save of props.saves) {
    if (!save.channel_id || !save.slot || held.has(save.id)) continue;
    (byChannel[save.channel_id] ??= []).push(save);
  }
  for (const list of Object.values(byChannel)) {
    list.sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  }
  return byChannel;
});
const backups = computed(() => props.saves.filter(isBackup));

const histories = reactive<Record<string, SnapshotSchema[] | null>>({});
const hasMore = reactive<Record<string, boolean>>({});
const loadingMore = ref<string | null>(null);

async function loadHistory(channel: ChannelSchema, more = false) {
  const loaded = histories[channel.id] ?? [];
  if (!more) histories[channel.id] = null;
  else loadingMore.value = channel.id;
  try {
    const { data } = await snapshotApi.getChannelHistory({
      channelId: channel.id,
      limit: HISTORY_PAGE,
      cursor: more ? loaded[loaded.length - 1]?.id : undefined,
    });
    if (!alive.value) return;
    histories[channel.id] = more ? [...loaded, ...data] : data;
    hasMore[channel.id] = data.length === HISTORY_PAGE;
  } catch (error) {
    if (!alive.value) return;
    histories[channel.id] = loaded;
    snackbar.error(t("channels.cant-load", { error: errorMessage(error) }), {
      icon: "mdi-close-circle",
    });
  } finally {
    loadingMore.value = null;
  }
}

const expandedId = ref<string | null>(null);
const expanded = computed(
  () => props.channels.find((c) => c.id === expandedId.value) ?? null,
);

function toggle(channel: ChannelSchema) {
  expandedId.value = expandedId.value === channel.id ? null : channel.id;
  if (expandedId.value && channel.current) void loadHistory(channel);
}

watch(view, (next) => {
  if (next !== "timeline") return;
  for (const channel of props.channels) {
    if (channel.current && histories[channel.id] === undefined) {
      void loadHistory(channel);
    }
  }
});

async function refresh() {
  await refetchRom(props.rom.id);
  if (!alive.value) return;
  const shown =
    view.value === "timeline"
      ? props.channels
      : expanded.value
        ? [expanded.value]
        : [];
  await Promise.all(shown.filter((c) => c.current).map((c) => loadHistory(c)));
}

const viewerTarget = ref<ViewerTarget | null>(null);
const busy = ref(false);

function reportFailure(error: unknown) {
  snackbar.error(t("channels.failed", { error: errorMessage(error) }), {
    icon: "mdi-close-circle",
  });
}

function openSnapshot(channel: ChannelSchema, snapshot: SnapshotSchema) {
  viewerTarget.value = { kind: "snapshot", channel, snapshot };
}
function openSave(channel: ChannelSchema, save: SaveSchema) {
  viewerTarget.value = { kind: "save", channel, save };
}
const viewerSaveOverTargets = computed(() =>
  viewerTarget.value
    ? saveOverTargets(props.rom.user_channels, viewerTarget.value.channel)
    : [],
);

const { canPlayEJS, canPlayStream } = useCanPlay(() => props.rom);
const playableCores = computed(() =>
  canPlayEJS.value
    ? [
        ...getSupportedEJSCores(
          props.rom.platform_slug,
          heartbeatStore.value.EMULATION,
          configStore.config.EJS_NETPLAY_ENABLED,
        ),
      ]
    : [],
);

const missingSaveIds = computed(() => {
  const ids = new Set<number>();
  for (const save of [...props.saves, ...(props.rom.user_saves ?? [])]) {
    if (save.missing_from_fs) ids.add(save.id);
  }
  return ids;
});

const canStreamTarget = computed(() => {
  if (!canPlayStream.value) return false;
  if (
    !supportsLanes(streamingStore.containerForPlatform(props.rom.platform_slug))
  ) {
    return false;
  }
  const target = viewerTarget.value;
  if (target?.kind !== "snapshot") return false;
  if (!target.channel.is_own || target.channel.is_hardcore) return false;
  const save = target.snapshot.save;
  return (
    !!save && save.format !== "neutral" && !missingSaveIds.value.has(save.id)
  );
});

function play(stateId: number | null) {
  const target = viewerTarget.value;
  if (target?.kind !== "snapshot") return;
  void router.push({
    path: playerPath(props.rom.id, "ejs"),
    query: {
      snapshot: String(target.snapshot.id),
      ...(stateId != null ? { state: String(stateId) } : {}),
    },
  });
}

function streamSnapshot() {
  const target = viewerTarget.value;
  if (target?.kind !== "snapshot") return;
  void router.push({
    path: playerPath(props.rom.id, "stream"),
    query: {
      channel: target.channel.id,
      snapshot: String(target.snapshot.id),
    },
  });
}

/**
 * Pushes `manifest`, asking first when it would replace a hardcore save.
 * A push that lost a race to another device refreshes instead of retrying.
 */
async function push(manifest: SnapshotManifest | null, done: string) {
  if (!manifest || busy.value) return;
  busy.value = true;
  try {
    try {
      await snapshotApi.pushSnapshot({ manifest });
    } catch (error) {
      if (!isAxiosError(error) || error.response?.status !== 409) throw error;
      if (!alive.value) return;
      if (!isHardcoreRefusal(error)) {
        snackbar.warning(t("channels.stale"), { icon: "mdi-sync-alert" });
        await refresh();
        return;
      }
      const ok = await confirm({
        title: t("channels.hardcore-title"),
        body: t("channels.hardcore-body"),
        confirmText: t("channels.hardcore-confirm"),
        tone: "warning",
      });
      if (!ok || !alive.value) return;
      await snapshotApi.pushSnapshot({
        manifest: { ...manifest, approve_hardcore_downgrade: true },
      });
    }
    if (!alive.value) return;
    snackbar.success(done, { icon: "mdi-check-bold" });
    viewerTarget.value = null;
    await refresh();
  } catch (error) {
    if (alive.value) reportFailure(error);
  } finally {
    busy.value = false;
  }
}

function restore() {
  const target = viewerTarget.value;
  if (target?.kind !== "snapshot") return;
  void push(
    restoreManifest(target.snapshot, target.channel),
    t("channels.restored"),
  );
}

async function removeState(core: string, slot: string) {
  const target = viewerTarget.value;
  if (target?.kind !== "snapshot" || busy.value) return;
  const isCurrent = target.snapshot.id === target.channel.current_snapshot_id;
  const ok = await confirm({
    title: t("channels.remove-state-named", {
      core,
      slot: stateSlotLabel(slot, t),
    }),
    body: t("channels.remove-state-body"),
    confirmText: isCurrent
      ? t("channels.remove-state")
      : t("channels.restore-without"),
    tone: "danger",
  });
  if (!ok || !alive.value) return;
  await push(
    withoutStateManifest(target.snapshot, target.channel, core, slot),
    t("channels.state-removed"),
  );
}

function saveOver(other: ChannelSchema) {
  const target = viewerTarget.value;
  if (target?.kind !== "snapshot") return;
  void push(
    restoreManifest(target.snapshot, other),
    t("channels.saved-over", { label: other.label }),
  );
}

function makeSnapshot() {
  const target = viewerTarget.value;
  if (target?.kind !== "save") return;
  void push(
    copySaveManifest(target.save, target.channel),
    t("channels.made-snapshot"),
  );
}

async function togglePin() {
  const target = viewerTarget.value;
  if (target?.kind !== "snapshot" || busy.value) return;
  busy.value = true;
  const isPinned = !target.snapshot.is_pinned;
  try {
    const { data } = await snapshotApi.setSnapshotPinned({
      id: target.snapshot.id,
      isPinned,
    });
    if (!alive.value) return;
    viewerTarget.value = { ...target, snapshot: data };
    const list = histories[target.channel.id];
    if (list) {
      histories[target.channel.id] = list.map((s) =>
        s.id === data.id ? data : s,
      );
    }
  } catch (error) {
    if (alive.value) reportFailure(error);
  } finally {
    busy.value = false;
  }
}

type LabelMode =
  | { kind: "new" }
  | { kind: "rename"; channel: ChannelSchema }
  | { kind: "fork"; snapshot: SnapshotSchema; romFileId: number };
const labelMode = ref<LabelMode | null>(null);

const labelDialog = computed(() => {
  const mode = labelMode.value;
  if (mode?.kind === "rename") {
    return {
      title: t("channels.rename-title"),
      confirmText: t("channels.rename"),
      initialLabel: mode.channel.label,
    };
  }
  if (mode?.kind === "fork") {
    return {
      title: t("channels.fork-title"),
      confirmText: t("channels.fork"),
      initialLabel: "",
    };
  }
  return {
    title: t("channels.new-title"),
    confirmText: t("channels.create"),
    initialLabel: "",
  };
});

const startOptions = computed<StartOption[]>(() =>
  labelMode.value?.kind === "new"
    ? [
        ...backups.value.map((save) => ({
          saveId: save.id,
          title: save.file_name,
        })),
        { saveId: null, title: t("channels.start-empty") },
      ]
    : [],
);

/** The ROM's file a new channel keys to: the one existing channels use, or else the one the server chooses. */
const defaultRomFileId = computed(
  () =>
    props.channels.find((c) => c.is_own && c.rom_file_id != null)
      ?.rom_file_id ??
    props.rom.channel_file_id ??
    null,
);

const { state: detached, execute: loadDetached } = useFetchState(
  (platformId: number) =>
    snapshotApi.getDetachedChannels({ platformId }).then(({ data }) => data),
  [] as ChannelSchema[],
  { immediate: false },
);
watch(
  () => (props.own ? props.rom.platform_id : null),
  (platformId) => {
    if (platformId != null) void loadDetached(platformId);
  },
  { immediate: true },
);

const attaching = ref<string | null>(null);

async function attach(channel: ChannelSchema) {
  const romFileId = defaultRomFileId.value;
  if (romFileId == null || attaching.value) return;
  attaching.value = channel.id;
  try {
    await snapshotApi.attachChannel({ id: channel.id, romFileId });
    if (!alive.value) return;
    snackbar.success(t("channels.attached"), { icon: "mdi-check-bold" });
    await refetchRom(props.rom.id);
    if (!alive.value) return;
    await loadDetached(props.rom.platform_id);
  } catch (error) {
    if (alive.value) reportFailure(error);
  } finally {
    attaching.value = null;
  }
}

function startFork() {
  const target = viewerTarget.value;
  const romFileId = target?.channel.rom_file_id ?? defaultRomFileId.value;
  if (target?.kind !== "snapshot" || romFileId == null) return;
  labelMode.value = { kind: "fork", snapshot: target.snapshot, romFileId };
}

async function submitLabel({ label, startFrom }: ChannelLabelSubmit) {
  const mode = labelMode.value;
  if (!mode || busy.value) return;
  if (mode.kind === "fork") {
    labelMode.value = null;
    await push(
      forkManifest(mode.snapshot, mode.romFileId, label),
      t("channels.forked"),
    );
    return;
  }
  busy.value = true;
  try {
    if (mode.kind === "rename") {
      await snapshotApi.updateChannel({ id: mode.channel.id, label });
      if (!alive.value) return;
      snackbar.success(t("channels.renamed"), { icon: "mdi-check-bold" });
      labelMode.value = null;
      await refresh();
      return;
    }
    const romFileId = defaultRomFileId.value;
    if (romFileId == null) return;
    const { data: created } = await snapshotApi.createChannel({
      romFileId,
      label,
    });
    if (!alive.value) return;
    labelMode.value = null;
    if (startFrom != null) {
      busy.value = false;
      await push(
        copySaveManifest({ id: startFrom }, created),
        t("channels.created"),
      );
      return;
    }
    snackbar.success(t("channels.created"), { icon: "mdi-check-bold" });
    await refresh();
  } catch (error) {
    if (alive.value) reportFailure(error);
  } finally {
    busy.value = false;
  }
}

async function toggleShare(channel: ChannelSchema) {
  const isPublic = !channel.is_public;
  if (isPublic) {
    const ok = await confirm({
      title: t("channels.share-title"),
      body: t("channels.share-body"),
      confirmText: t("channels.share"),
      tone: "warning",
    });
    if (!ok || !alive.value) return;
  }
  try {
    await snapshotApi.updateChannel({ id: channel.id, isPublic });
    if (!alive.value) return;
    snackbar.success(
      isPublic ? t("channels.shared-done") : t("channels.unshared"),
      {
        icon: "mdi-check-bold",
      },
    );
    await refresh();
  } catch (error) {
    if (alive.value) reportFailure(error);
  }
}

async function deleteChannel(channel: ChannelSchema) {
  const ok = await confirm({
    title: t("channels.delete-title", { label: channel.label }),
    body: t("channels.delete-body", {
      pinned: (histories[channel.id] ?? []).filter((s) => s.is_pinned).length,
      legacy: legacySaves.value[channel.id]?.length ?? 0,
    }),
    confirmText: t("channels.delete"),
    tone: "danger",
    requireTyped: channel.label,
  });
  if (!ok || !alive.value) return;
  try {
    await snapshotApi.deleteChannel({ id: channel.id });
  } catch (error) {
    if (alive.value) reportFailure(error);
    return;
  }
  if (!alive.value) return;
  expandedId.value = null;
  snackbar.success(t("channels.deleted"), { icon: "mdi-check-bold" });
  await refresh();
}
</script>

<template>
  <div class="r-channels" v-bind="$attrs">
    <header class="r-channels__head">
      <div class="r-channels__heading">
        <h4 class="r-channels__title">{{ t("channels.section") }}</h4>
        <DocsLink docs="save-channels" :topic="t('channels.section')" />
      </div>
      <div class="r-channels__tools">
        <RSegmentedControl
          v-model="view"
          :items="viewItems"
          :aria-label="t('channels.view-label')"
        />
        <RButton
          v-if="own"
          variant="outlined"
          size="small"
          prepend-icon="mdi-plus"
          :disabled="defaultRomFileId == null"
          @click="labelMode = { kind: 'new' }"
        >
          {{ t("channels.new") }}
        </RButton>
      </div>
    </header>

    <p v-if="channels.length === 0" class="r-channels__empty">
      {{ t("channels.none") }}
    </p>
    <div v-else-if="view === 'tiles'" class="r-channels__tiles">
      <template v-for="channel in channels" :key="channel.id">
        <ChannelFan
          v-if="expandedId === channel.id"
          :channel="channel"
          :history="channel.current ? (histories[channel.id] ?? null) : []"
          :legacy-saves="legacySaves[channel.id] ?? []"
          :has-more="!!hasMore[channel.id]"
          :loading-more="loadingMore === channel.id"
          @collapse="expandedId = null"
          @open-snapshot="openSnapshot(channel, $event)"
          @open-save="openSave(channel, $event)"
          @rename="labelMode = { kind: 'rename', channel }"
          @toggle-share="toggleShare(channel)"
          @delete="deleteChannel(channel)"
          @load-more="loadHistory(channel, true)"
        />
        <ChannelTile
          v-else
          :channel="channel"
          :legacy-saves="legacySaves[channel.id] ?? []"
          :data-focus-key="channel.id"
          @open="toggle(channel)"
        />
      </template>
    </div>
    <ChannelTimeline
      v-else
      :channels="channels"
      :histories="histories"
      :legacy-saves="legacySaves"
      @open-snapshot="openSnapshot"
      @open-save="openSave"
    />

    <section v-if="own && detached.length > 0" class="r-channels__detached">
      <h5 class="r-channels__detached-title">{{ t("channels.detached") }}</h5>
      <p class="r-channels__empty">{{ t("channels.detached-hint") }}</p>
      <div
        v-for="channel in detached"
        :key="channel.id"
        class="r-channels__detached-row"
      >
        <span class="r-channels__detached-label">{{ channel.label }}</span>
        <span class="r-channels__detached-count">{{
          t("channels.snapshots-n", channel.snapshot_count, {
            named: { n: channel.snapshot_count },
          })
        }}</span>
        <RButton
          variant="outlined"
          size="small"
          prepend-icon="mdi-link-variant"
          :loading="attaching === channel.id"
          :disabled="attaching !== null || defaultRomFileId == null"
          @click="attach(channel)"
        >
          {{ t("channels.attach") }}
        </RButton>
      </div>
    </section>

    <SnapshotViewer
      :target="viewerTarget"
      :save-over-targets="viewerSaveOverTargets"
      :busy="busy"
      :playable-cores="playableCores"
      :can-stream="canStreamTarget"
      @close="viewerTarget = null"
      @play="play"
      @stream="streamSnapshot"
      @restore="restore"
      @remove-state="removeState"
      @fork="startFork"
      @save-over="saveOver"
      @toggle-pin="togglePin"
      @make-snapshot="makeSnapshot"
      @download="(path, name) => emit('download', path, name)"
    />

    <ChannelLabelDialog
      :model-value="labelMode !== null"
      :title="labelDialog.title"
      :confirm-text="labelDialog.confirmText"
      :initial-label="labelDialog.initialLabel"
      :start-options="startOptions"
      :busy="busy"
      @update:model-value="!$event && (labelMode = null)"
      @submit="submitLabel"
    />
  </div>
</template>

<style scoped>
.r-channels {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}
.r-channels__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-3);
}
.r-channels__heading {
  display: flex;
  align-items: center;
  gap: 4px;
}
.r-channels__title {
  margin: 0;
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--r-color-fg-muted);
}
.r-channels__tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--r-space-2);
}
.r-channels__empty {
  margin: 0;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}
.r-channels__detached {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
}
.r-channels__detached-title {
  margin: 0;
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
}
.r-channels__detached-row {
  display: flex;
  align-items: center;
  gap: var(--r-space-3);
  padding: var(--r-space-2) var(--r-space-3);
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
}
.r-channels__detached-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-weight: var(--r-font-weight-semibold);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.r-channels__detached-count {
  flex: none;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}
.r-channels__tiles {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: var(--r-space-4);
}
</style>
