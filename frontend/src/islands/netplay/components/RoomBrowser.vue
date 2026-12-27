<script setup lang="ts">
// RoomBrowser: the rooms open for a game, and the form that opens another.
import { computed, nextTick, ref, useTemplateRef } from "vue";
import { useI18n } from "vue-i18n";
import type { RoomsResponse } from "@/__generated__";
import type { CreateRoom } from "@/islands/netplay/composables/useOnlinePlay";
import {
  RButton,
  REmptyState,
  RForm,
  RSegmentedControl,
  RSpinner,
  RTag,
  RTextField,
} from "@/lib";
import { focusFromInput } from "@/utils/autofocus";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  rooms: Record<string, RoomsResponse>;
  loading: boolean;
  /** The name a new room starts with. */
  defaultName: string;
  /** Whether players can share one game. */
  solo: boolean;
  /** How many players the console can take. */
  maxPlayers: number;
  /** Whether two machines can be linked by a cable. */
  link: boolean;
}>();
const emit = defineEmits<{
  refresh: [];
  join: [id: string, password?: string];
  create: [options: CreateRoom];
}>();

const { t } = useI18n();

const MAX_NAME_LENGTH = 64;
const MIN_PLAYERS = 2;

const name = ref(props.defaultName);
const password = ref("");
const players = ref(MIN_PLAYERS);
const mode = ref<"together" | "link">(props.solo ? "together" : "link");
const joining = ref<string | null>(null);
const joinPassword = ref("");
const list = useTemplateRef<HTMLElement>("list");

const modes = computed(() => [
  {
    id: "together" as const,
    label: t("netplay.together"),
    icon: "mdi-monitor-multiple",
  },
  {
    id: "link" as const,
    label: t("netplay.link-cable"),
    icon: "mdi-connection",
  },
]);
const playerCounts = computed(() =>
  Array.from({ length: props.maxPlayers - MIN_PLAYERS + 1 }, (_, i) => ({
    id: MIN_PLAYERS + i,
    label: String(MIN_PLAYERS + i),
  })),
);

async function askPassword(id: string) {
  joining.value = id;
  joinPassword.value = "";
  await nextTick();
  const field = list.value?.querySelector("input");
  if (field) focusFromInput(field);
}

function onJoin(id: string) {
  if (!props.rooms[id]?.hasPassword) emit("join", id);
  else if (joining.value !== id) void askPassword(id);
  else if (joinPassword.value) emit("join", id, joinPassword.value);
}

function onCreate() {
  const trimmed = name.value.trim();
  if (!trimmed) return;
  emit("create", {
    name: trimmed,
    password: password.value,
    maxPlayers: players.value,
    link: mode.value === "link",
  });
}
</script>

<template>
  <div class="room-browser" v-bind="$attrs">
    <section class="room-browser__section">
      <header class="room-browser__head">
        <h3 class="room-browser__heading">{{ t("netplay.open-rooms") }}</h3>
        <RSpinner v-if="loading" :size="16" :aria-label="t('common.loading')" />
        <RButton
          variant="text"
          size="small"
          prepend-icon="mdi-refresh"
          class="room-browser__refresh"
          @click="emit('refresh')"
        >
          {{ t("netplay.refresh") }}
        </RButton>
      </header>
      <REmptyState
        v-if="!Object.keys(rooms).length"
        icon="mdi-account-group-outline"
        :icon-size="32"
        size="small"
        :title="t('netplay.no-rooms')"
        :hint="t('netplay.no-rooms-hint')"
      />
      <ul v-else ref="list" class="room-browser__rooms">
        <li v-for="(room, id) in rooms" :key="id" class="room-browser__room">
          <div class="room-browser__room-text">
            <span class="room-browser__room-name">{{ room.room_name }}</span>
            <span class="room-browser__room-meta">
              {{ t("netplay.hosted-by", { name: room.player_name }) }}
            </span>
          </div>
          <RTag
            v-if="room.link"
            size="small"
            prepend-icon="mdi-connection"
            :text="t('netplay.link-cable')"
          />
          <RTag
            size="small"
            :prepend-icon="room.hasPassword ? 'mdi-lock' : 'mdi-account'"
            :text="
              t('netplay.player-count', {
                current: room.current,
                max: room.max,
              })
            "
          />
          <RForm
            v-if="joining === id"
            class="room-browser__unlock"
            @submit="onJoin(id)"
          >
            <RTextField
              v-model="joinPassword"
              type="password"
              density="compact"
              variant="outlined"
              hide-details
              autocomplete="off"
              :label="t('netplay.password')"
            />
          </RForm>
          <RButton
            size="small"
            variant="flat"
            color="primary"
            :disabled="
              room.current >= room.max || (joining === id && !joinPassword)
            "
            :aria-label="t('netplay.join-room', { name: room.room_name })"
            @click="onJoin(id)"
          >
            {{ t("netplay.join") }}
          </RButton>
        </li>
      </ul>
    </section>

    <section class="room-browser__section">
      <h3 class="room-browser__heading">{{ t("netplay.create-room") }}</h3>
      <RForm class="room-browser__form" @submit="onCreate">
        <RSegmentedControl
          v-if="solo && link"
          v-model="mode"
          variant="tab"
          class="room-browser__mode"
          :items="modes"
          :aria-label="t('netplay.create-room')"
        />
        <p v-if="mode === 'link'" class="room-browser__hint">
          {{ t("netplay.link-cable-hint") }}
        </p>
        <RTextField
          v-model="name"
          variant="outlined"
          density="comfortable"
          hide-details
          :maxlength="MAX_NAME_LENGTH"
          :label="t('netplay.room-name')"
        />
        <RTextField
          v-model="password"
          type="password"
          variant="outlined"
          density="comfortable"
          hide-details
          autocomplete="new-password"
          :label="t('netplay.password-optional')"
        />
        <div class="room-browser__row">
          <template v-if="mode === 'together' && playerCounts.length > 1">
            <span class="room-browser__label">{{ t("netplay.players") }}</span>
            <RSegmentedControl
              v-model="players"
              :items="playerCounts"
              :aria-label="t('netplay.players')"
            />
          </template>
          <RButton
            type="submit"
            variant="flat"
            color="primary"
            prepend-icon="mdi-plus"
            class="room-browser__create"
            :disabled="!name.trim()"
          >
            {{ t("netplay.create-room") }}
          </RButton>
        </div>
      </RForm>
    </section>
  </div>
</template>

<style scoped>
.room-browser,
.room-browser__section,
.room-browser__form {
  display: flex;
  flex-direction: column;
}
.room-browser {
  gap: 24px;
}
.room-browser__section,
.room-browser__form {
  gap: 12px;
}
.room-browser__head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 32px;
}
.room-browser__refresh {
  margin-left: auto;
}
.room-browser__heading {
  margin: 0;
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
}
.room-browser__rooms {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.room-browser__room {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-surface);
}
.room-browser__room-text {
  display: flex;
  flex: 1 1 140px;
  flex-direction: column;
  min-width: 0;
}
.room-browser__room-name {
  overflow: hidden;
  color: var(--r-color-fg);
  font-weight: var(--r-font-weight-medium);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.room-browser__room-meta,
.room-browser__hint,
.room-browser__label {
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}
.room-browser__hint {
  margin: 0;
}
.room-browser__mode {
  align-self: flex-start;
}
.room-browser__unlock {
  flex: 1 1 160px;
}
.room-browser__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.room-browser__create {
  margin-left: auto;
}
</style>
