<script setup lang="ts">
// OnlinePlay: the dialog from the open rooms through the lobby, then the stage.
// The host view opens it and hides its own contents while `running`.
import { useIntervalFn } from "@vueuse/core";
import { computed, toRef, watch } from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteLeave } from "vue-router";
import DocsLink from "@/components/shared/DocsLink.vue";
import { useUnloadGuard } from "@/composables/useUnloadGuard";
import {
  useOnlinePlay,
  type EntryError,
} from "@/islands/netplay/composables/useOnlinePlay";
import type { SaveChoice } from "@/islands/netplay/saves";
import { RAlert, RChip, RDialog, RSpinner } from "@/lib";
import storeAuth from "@/stores/auth";
import type { DetailedRom } from "@/stores/roms";
import OnlineStage from "./OnlineStage.vue";
import RoomBrowser from "./RoomBrowser.vue";
import RoomLobby from "./RoomLobby.vue";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  rom: DetailedRom;
  core: string | null;
  fileIds: number[];
  saveChoice: SaveChoice;
  /** Whether a save state is selected, which online play ignores. */
  stateSelected: boolean;
  bezelUrl: string | null;
}>();
const open = defineModel<boolean>("open", { required: true });
const running = defineModel<boolean>("running", { required: true });

const { t } = useI18n();
const auth = storeAuth();

const ROOMS_REFRESH_MS = 5000;
const ERRORS: Record<EntryError, string> = {
  build: "netplay.error-build",
  missing: "netplay.error-missing",
  full: "netplay.error-full",
  password: "netplay.error-password",
  forbidden: "netplay.error-forbidden",
  duplicate: "netplay.error-duplicate",
  elsewhere: "netplay.error-elsewhere",
  noLink: "netplay.error-no-link",
  busy: "netplay.error-busy",
  offline: "netplay.error-offline",
  core: "netplay.error-core",
  download: "netplay.error-download",
  archive: "netplay.error-archive",
  theirGame: "netplay.error-their-game",
  unknown: "netplay.error-unknown",
};

const play = useOnlinePlay({
  rom: toRef(props, "rom"),
  core: toRef(props, "core"),
  files: () => props.fileIds,
  save: () => props.saveChoice,
});
const { step, error, lobby, rooms, loadingRooms, progress } = play;

const dialogOpen = computed({
  get: () => open.value && step.value !== "game",
  set: (next) => {
    open.value = next;
    if (!next) void play.leave();
  },
});
const title = computed(() =>
  step.value === "lobby" ? lobby.name : t("netplay.play-online"),
);
const defaultName = computed(() =>
  t("netplay.default-room-name", { name: auth.user?.username ?? "" }),
);

watch(open, (now) => now && void play.refresh(), { immediate: true });
useIntervalFn(() => {
  if (open.value && step.value === "browse") void play.refresh();
}, ROOMS_REFRESH_MS);

watch(step, (now, before) => {
  running.value = now === "game";
  // Leaving the game goes back to the play screen, not to the list.
  if (before === "game" && !error.value) open.value = false;
});

useUnloadGuard(() => step.value === "game");
onBeforeRouteLeave(() => play.leave());
</script>

<template>
  <OnlineStage
    v-if="step === 'game'"
    v-bind="$attrs"
    :play="play"
    :bezel-url="bezelUrl"
  />
  <RDialog
    v-model="dialogOpen"
    icon="mdi-account-group"
    :width="560"
    scroll-content
  >
    <template #header>
      <span class="online-play__title">
        {{ title }}
        <RChip size="x-small" color="primary">{{ t("common.beta") }}</RChip>
      </span>
    </template>
    <template #header-actions>
      <DocsLink dialog docs="netplay" :topic="t('netplay.play-online')" />
    </template>
    <template #content>
      <div class="online-play">
        <RAlert
          v-if="error"
          type="error"
          density="compact"
          :text="t(ERRORS[error])"
        />
        <template v-if="step === 'browse'">
          <p class="online-play__hint">{{ t("netplay.hint") }}</p>
          <RAlert
            type="warning"
            density="compact"
            icon="mdi-flask-outline"
            :text="t('netplay.beta-notice')"
          />
          <RoomBrowser
            :rooms="rooms"
            :loading="loadingRooms"
            :default-name="defaultName"
            :solo="play.soloAvailable.value"
            :max-players="play.maxPlayers.value"
            :link="play.linkAvailable.value"
            @refresh="play.refresh"
            @join="play.join"
            @create="play.create"
          />
        </template>
        <div v-else-if="step === 'entering'" class="online-play__entering">
          <RSpinner :size="32" :aria-label="t('common.loading')" />
        </div>
        <RoomLobby
          v-else-if="step === 'lobby'"
          :seats="lobby.seats"
          :link="lobby.link"
          :is-host="lobby.isHost"
          :is-ready="lobby.isReady"
          :can-ready="lobby.canReady"
          :can-start="lobby.canStart"
          :progress="progress"
          :state-ignored="stateSelected"
          @toggle-ready="play.toggleReady"
          @start="play.start"
          @leave="play.leave"
        />
      </div>
    </template>
  </RDialog>
</template>

<style scoped>
.online-play__title {
  display: flex;
  align-items: center;
  gap: 8px;
}
.online-play {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.online-play__hint {
  margin: 0;
  color: var(--r-color-fg-secondary);
  font-size: var(--r-font-size-sm);
}
.online-play__entering {
  display: grid;
  place-items: center;
  min-height: 160px;
}
</style>
