<script setup lang="ts">
// Grouped save picker for streaming launch: composes the shared snapshot
// channel tiles, fanned snapshot cards, and timeline graph for own
// non-hardcore lanes, followed by unchannelled legacy saves.
import { computed, reactive, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type {
  ChannelSchema,
  SaveSchema,
  SnapshotSchema,
} from "@/__generated__";
import AssetList from "@/components/shared/AssetList.vue";
import { useIsAlive } from "@/composables/useIsAlive";
import snapshotsApi from "@/islands/snapshots/api";
import ChannelFan from "@/islands/snapshots/components/ChannelFan.vue";
import ChannelTile from "@/islands/snapshots/components/ChannelTile.vue";
import ChannelTimeline from "@/islands/snapshots/components/ChannelTimeline.vue";
import { useStreamingStore } from "@/islands/streaming/store";
import { RSegmentedControl, type SegmentedControlItem } from "@/lib";
import { emulatorKey, type Asset } from "@/utils/assets";
import { errorMessage } from "@/utils/errorMessage";

export type StreamSavePick =
  | { kind: "lane"; channelId: string; snapshotId: number | null }
  | { kind: "save"; saveId: number };

type View = "tiles" | "timeline";

const HISTORY_LIMIT = 20;
const BROKER_ARCHIVE_SUFFIX = ".saves.zip";

const props = withDefaults(
  defineProps<{
    lanes: readonly ChannelSchema[];
    legacySaves: readonly SaveSchema[];
    selected: StreamSavePick | null;
    emulator: string | null;
    importsSaves: boolean;
    missingSaveIds?: ReadonlySet<number>;
  }>(),
  {
    missingSaveIds: () => new Set<number>(),
  },
);

const emit = defineEmits<{
  select: [pick: StreamSavePick];
  historyLoaded: [channelId: string, snapshots: SnapshotSchema[]];
}>();

const { t } = useI18n();
const alive = useIsAlive();
const streamingStore = useStreamingStore();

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

const expandedId = ref<string | null>(null);
const historyByChannel = reactive<Record<string, SnapshotSchema[] | null>>({});
const hasMore = reactive<Record<string, boolean>>({});
const loadingMore = ref<string | null>(null);
const errorByChannel = reactive<Record<string, string | null>>({});
const requestSeqByChannel: Record<string, number> = {};
const seenVersions = new Map<string, string>();

function isBrokerArchive(fileName: string): boolean {
  return fileName.toLowerCase().endsWith(BROKER_ARCHIVE_SUFFIX);
}

/** Why a snapshot cannot be booted on this container, or null when it can. */
function disabledReason(snapshot: SnapshotSchema | null): string | null {
  // An empty lane boots with no save and files the session's exit on it.
  if (snapshot === null) return null;
  const save = snapshot.save;
  if (!save) return t("play.snapshot-no-save");
  if (save.format === "neutral") return t("play.snapshot-unavailable");
  if (props.missingSaveIds.has(save.id)) return t("play.snapshot-missing");

  const containerEmu = emulatorKey(props.emulator);
  const saveEmu = emulatorKey(save.emulator);
  if (
    containerEmu &&
    saveEmu === containerEmu &&
    isBrokerArchive(save.file_name)
  ) {
    return null;
  }
  if (props.importsSaves) return null;

  if (!isBrokerArchive(save.file_name)) {
    return t("play.snapshot-not-archive");
  }
  const label = streamingStore.emulatorLabel(save.emulator).trim();
  if (!label) return t("play.snapshot-unavailable");
  return t("play.snapshot-different-emulator", {
    emulator: label,
  });
}

function channelVersion(channel: ChannelSchema): string {
  return `${channel.current_snapshot_id ?? ""}:${channel.snapshot_count}`;
}

async function loadHistory(
  channel: ChannelSchema,
  more = false,
): Promise<void> {
  const loaded = historyByChannel[channel.id] ?? [];
  const seq = (requestSeqByChannel[channel.id] ?? 0) + 1;
  requestSeqByChannel[channel.id] = seq;
  if (!more) {
    historyByChannel[channel.id] = null;
  } else {
    loadingMore.value = channel.id;
  }
  errorByChannel[channel.id] = null;
  try {
    const { data } = await snapshotsApi.getChannelHistory({
      channelId: channel.id,
      limit: HISTORY_LIMIT,
      cursor: more ? loaded[loaded.length - 1]?.id : undefined,
    });
    if (!alive.value || requestSeqByChannel[channel.id] !== seq) return;
    const merged = more ? [...loaded, ...data] : data;
    historyByChannel[channel.id] = merged;
    hasMore[channel.id] = data.length === HISTORY_LIMIT;
    emit("historyLoaded", channel.id, merged);
  } catch (err: unknown) {
    if (!alive.value || requestSeqByChannel[channel.id] !== seq) return;
    historyByChannel[channel.id] = loaded;
    errorByChannel[channel.id] = t("channels.cant-load", {
      error: errorMessage(err),
    });
  } finally {
    if (alive.value && loadingMore.value === channel.id) {
      loadingMore.value = null;
    }
  }
}

watch(
  () => props.lanes,
  (lanes) => {
    const byId = new Map(lanes.map((c) => [c.id, c]));
    for (const id of [...seenVersions.keys()]) {
      const channel = byId.get(id);
      if (!channel) {
        seenVersions.delete(id);
        delete historyByChannel[id];
        delete hasMore[id];
        delete errorByChannel[id];
        if (expandedId.value === id) expandedId.value = null;
        requestSeqByChannel[id] = (requestSeqByChannel[id] ?? 0) + 1;
        continue;
      }
      const nextVersion = channelVersion(channel);
      if (seenVersions.get(id) !== nextVersion) {
        seenVersions.set(id, nextVersion);
        delete historyByChannel[id];
        delete hasMore[id];
        errorByChannel[id] = null;
        requestSeqByChannel[id] = (requestSeqByChannel[id] ?? 0) + 1;
        if (expandedId.value === id) {
          if (channel.current && channel.snapshot_count > 1) {
            void loadHistory(channel);
          } else {
            expandedId.value = null;
          }
        } else if (view.value === "timeline" && channel.current) {
          void loadHistory(channel);
        }
      }
    }
    for (const channel of lanes) {
      if (!seenVersions.has(channel.id)) {
        seenVersions.set(channel.id, channelVersion(channel));
        if (view.value === "timeline" && channel.current) {
          void loadHistory(channel);
        }
      }
    }
  },
  { immediate: true },
);

watch(view, (next) => {
  if (next !== "timeline") return;
  for (const channel of props.lanes) {
    if (channel.current && !(channel.id in historyByChannel)) {
      void loadHistory(channel);
    }
  }
});

function isChannelSelected(channel: ChannelSchema): boolean {
  return (
    props.selected?.kind === "lane" && props.selected.channelId === channel.id
  );
}

function selectedSnapshotIdFor(channel: ChannelSchema): number | null {
  if (!isChannelSelected(channel) || props.selected?.kind !== "lane") {
    return null;
  }
  return props.selected.snapshotId ?? channel.current_snapshot_id ?? null;
}

const selectedTimelineSnapshotId = computed<number | null>(() => {
  const selected = props.selected;
  if (selected?.kind !== "lane") return null;
  if (selected.snapshotId !== null) return selected.snapshotId;
  const channel = props.lanes.find((c) => c.id === selected.channelId);
  return channel?.current_snapshot_id ?? null;
});

function tileDisabled(channel: ChannelSchema): boolean {
  return (
    channel.snapshot_count <= 1 && disabledReason(channel.current) !== null
  );
}

function openTile(channel: ChannelSchema): void {
  if (channel.current === null) {
    emit("select", { kind: "lane", channelId: channel.id, snapshotId: null });
    return;
  }
  if (channel.snapshot_count <= 1) {
    if (disabledReason(channel.current) !== null) return;
    emit("select", { kind: "lane", channelId: channel.id, snapshotId: null });
    return;
  }
  expandedId.value = channel.id;
  if (!(channel.id in historyByChannel)) {
    void loadHistory(channel);
  }
  if (!isChannelSelected(channel) && disabledReason(channel.current) === null) {
    emit("select", { kind: "lane", channelId: channel.id, snapshotId: null });
  }
}

function pickSnapshot(channel: ChannelSchema, snapshot: SnapshotSchema): void {
  if (disabledReason(snapshot) !== null) return;
  emit("select", {
    kind: "lane",
    channelId: channel.id,
    snapshotId:
      snapshot.id === channel.current_snapshot_id ? null : snapshot.id,
  });
}

function pickLegacySave(asset: Asset): void {
  emit("select", { kind: "save", saveId: (asset as SaveSchema).id });
}

const timelineErrors = computed<string[]>(() =>
  props.lanes
    .map((c) => errorByChannel[c.id])
    .filter((msg): msg is string => Boolean(msg)),
);
</script>

<template>
  <div class="r-stream-save-picker">
    <div class="r-stream-save-picker__head">
      <RSegmentedControl
        v-model="view"
        :items="viewItems"
        :aria-label="t('channels.view-label')"
      />
    </div>

    <div v-if="view === 'tiles'" class="r-stream-save-picker__tiles">
      <template v-for="channel in lanes" :key="channel.id">
        <div
          v-if="expandedId === channel.id"
          class="r-stream-save-picker__fan-wrap"
        >
          <ChannelFan
            :channel="channel"
            :history="
              channel.current ? (historyByChannel[channel.id] ?? null) : []
            "
            :legacy-saves="[]"
            :has-more="!!hasMore[channel.id]"
            :loading-more="loadingMore === channel.id"
            :manageable="false"
            :selected-snapshot-id="selectedSnapshotIdFor(channel)"
            :disabled-reason="disabledReason"
            @collapse="expandedId = null"
            @open-snapshot="pickSnapshot(channel, $event)"
            @load-more="loadHistory(channel, true)"
          />
          <p
            v-if="errorByChannel[channel.id]"
            class="r-stream-save-picker__history-error"
          >
            {{ errorByChannel[channel.id] }}
          </p>
        </div>
        <ChannelTile
          v-else
          :channel="channel"
          :legacy-saves="[]"
          :selected="isChannelSelected(channel)"
          :disabled="tileDisabled(channel)"
          :disabled-reason="disabledReason(channel.current)"
          :data-channel-id="channel.id"
          @open="openTile(channel)"
        />
      </template>
    </div>

    <template v-else>
      <p
        v-for="(err, idx) in timelineErrors"
        :key="idx"
        class="r-stream-save-picker__history-error"
      >
        {{ err }}
      </p>
      <ChannelTimeline
        :channels="[...lanes]"
        :histories="historyByChannel"
        :legacy-saves="{}"
        :selected-snapshot-id="selectedTimelineSnapshotId"
        :disabled-reason="disabledReason"
        @open-snapshot="pickSnapshot"
      />
    </template>

    <div v-if="legacySaves.length > 0" class="r-stream-save-picker__legacy">
      <div class="r-stream-save-picker__legacy-head">
        <span>{{ t("play.legacy-saves") }}</span>
        <span class="r-stream-save-picker__legacy-count">{{
          legacySaves.length
        }}</span>
      </div>
      <AssetList
        :assets="[...legacySaves]"
        type="save"
        :selected-id="selected?.kind === 'save' ? selected.saveId : null"
        :group-by-slot="false"
        :scrollable="false"
        @select="pickLegacySave"
      />
    </div>
  </div>
</template>

<style scoped>
.r-stream-save-picker {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}

.r-stream-save-picker__head {
  display: flex;
  align-items: center;
  justify-content: flex-end;
}

.r-stream-save-picker__tiles {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: var(--r-space-4);
}

.r-stream-save-picker__fan-wrap {
  grid-column: 1 / -1;
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  min-width: 0;
}

.r-stream-save-picker__history-error {
  margin: 0;
  font-size: var(--r-font-size-xs);
  color: var(--r-color-danger-fg);
}

.r-stream-save-picker__legacy {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--r-color-border);
}

.r-stream-save-picker__legacy-head {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--r-font-size-xs);
  font-weight: var(--r-font-weight-semibold);
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--r-color-fg-muted);
}

.r-stream-save-picker__legacy-count {
  font-weight: var(--r-font-weight-regular);
}
</style>
