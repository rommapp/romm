<script setup lang="ts">
// RoomLobby: who is in the room, what keeps each of them from starting, and
// the ready or start button.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import type { LobbySeat } from "@/islands/netplay/composables/useOnlinePlay";
import type { Mismatch } from "@/islands/netplay/match";
import type { Path } from "@/islands/netplay/transport";
import { RAlert, RAvatar, RButton, RProgressLinear, RTag } from "@/lib";
import type { RTagTone } from "@/lib/primitives/RTag";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  seats: LobbySeat[];
  link: boolean;
  isHost: boolean;
  isReady: boolean;
  canReady: boolean;
  canStart: boolean;
  /** How much of the game is downloaded, from 0 to 1, or null when it is not under way. */
  progress: number | null;
  /** Whether a save state is selected, which online play leaves out. */
  stateIgnored: boolean;
}>();
const emit = defineEmits<{ toggleReady: []; start: []; leave: [] }>();

const { t } = useI18n();

// A reload fixes these, so they are spelled out under the player's name.
const MISMATCHES: Record<Exclude<Mismatch, "unready" | "loading">, string> = {
  protocol: "netplay.mismatch-protocol",
  core: "netplay.mismatch-core",
  game: "netplay.mismatch-game",
};
const PATHS: Record<Path, { label: string; tone: RTagTone; icon: string }> = {
  direct: {
    label: "netplay.path-direct",
    tone: "success",
    icon: "mdi-lan-connect",
  },
  relay: {
    label: "netplay.path-relay",
    tone: "info",
    icon: "mdi-server-network",
  },
  silent: {
    label: "netplay.path-silent",
    tone: "neutral",
    icon: "mdi-lan-pending",
  },
};

const rows = computed(() =>
  props.seats.map((seat) => {
    const { mismatch } = seat;
    return {
      ...seat,
      problem:
        mismatch && mismatch !== "unready" && mismatch !== "loading"
          ? t(MISMATCHES[mismatch])
          : null,
      status:
        mismatch === "loading"
          ? t("netplay.mismatch-loading")
          : mismatch === "unready"
            ? t("netplay.not-ready")
            : t("netplay.ready"),
      line: PATHS[seat.path],
    };
  }),
);
const hostName = computed(
  () => props.seats.find(({ isHost }) => isHost)?.name ?? "",
);
</script>

<template>
  <div class="room-lobby" v-bind="$attrs">
    <ul class="room-lobby__seats" :aria-label="t('netplay.players')">
      <li v-for="row in rows" :key="row.id" class="room-lobby__seat">
        <RAvatar :size="36" color="primary" variant="translucent">
          {{ row.name.slice(0, 1).toUpperCase() }}
        </RAvatar>
        <div class="room-lobby__who">
          <span class="room-lobby__name">{{ row.name }}</span>
          <span class="room-lobby__tags">
            <RTag v-if="row.isSelf" size="small" :text="t('netplay.you')" />
            <RTag
              v-if="row.isHost"
              size="small"
              prepend-icon="mdi-crown"
              :text="t('netplay.host')"
            />
            <RTag
              v-if="!row.isSelf"
              size="small"
              :tone="row.line.tone"
              :prepend-icon="row.line.icon"
              :text="t(row.line.label)"
            />
            <RTag
              v-if="row.ping !== null && row.path !== 'silent'"
              size="small"
              :text="t('netplay.ping', { ms: Math.round(row.ping) })"
            />
          </span>
        </div>
        <span
          v-if="!row.problem"
          class="room-lobby__status"
          :class="{ 'room-lobby__status--ready': !row.mismatch }"
        >
          {{ row.status }}
        </span>
        <p v-else class="room-lobby__problem" role="alert">
          {{ row.problem }}
        </p>
      </li>
    </ul>

    <div v-if="progress !== null" class="room-lobby__progress">
      <span class="room-lobby__hint">{{ t("netplay.downloading") }}</span>
      <RProgressLinear
        :model-value="progress * 100"
        :indeterminate="!progress"
        :aria-label="t('netplay.downloading')"
      />
    </div>

    <p class="room-lobby__hint">
      {{ t(link ? "netplay.link-save-hint" : "netplay.host-save-hint") }}
    </p>
    <RAlert
      v-if="stateIgnored && (isHost || link)"
      type="info"
      density="compact"
      :text="t('netplay.state-ignored')"
    />
    <p v-if="seats.length < 2" class="room-lobby__hint" role="status">
      {{ t("netplay.waiting-for-players") }}
    </p>
    <p v-else-if="!isHost && isReady" class="room-lobby__hint" role="status">
      {{ t("netplay.waiting-for-start", { name: hostName }) }}
    </p>

    <RButton
      v-if="isHost"
      size="large"
      variant="flat"
      color="primary"
      block
      prepend-icon="mdi-play"
      :disabled="!canStart"
      @click="emit('start')"
    >
      {{ t("netplay.start") }}
    </RButton>
    <RButton
      v-else
      size="large"
      :variant="isReady ? 'outlined' : 'flat'"
      :color="isReady ? undefined : 'primary'"
      block
      :prepend-icon="isReady ? undefined : 'mdi-check'"
      :disabled="!canReady"
      @click="emit('toggleReady')"
    >
      {{ t(isReady ? "netplay.cancel-ready" : "netplay.ready") }}
    </RButton>
    <RButton
      variant="text"
      prepend-icon="mdi-arrow-left"
      @click="emit('leave')"
    >
      {{ t("netplay.leave-room") }}
    </RButton>
  </div>
</template>

<style scoped>
.room-lobby {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.room-lobby__seats {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.room-lobby__seat {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-surface);
}
.room-lobby__who {
  display: flex;
  flex: 1 1 160px;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}
.room-lobby__name {
  overflow: hidden;
  color: var(--r-color-fg);
  font-weight: var(--r-font-weight-medium);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.room-lobby__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.room-lobby__status,
.room-lobby__hint {
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}
.room-lobby__status--ready {
  color: var(--r-color-success);
  font-weight: var(--r-font-weight-medium);
}
.room-lobby__problem {
  flex: 1 1 100%;
  margin: 0;
  color: var(--r-color-danger);
  font-size: var(--r-font-size-sm);
}
.room-lobby__hint {
  margin: 0;
}
.room-lobby__progress {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
</style>
