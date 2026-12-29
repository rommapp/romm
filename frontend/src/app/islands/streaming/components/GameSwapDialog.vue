<script setup lang="ts">
// The in-session game picker: the host chooses a collection, then a game, and
// the session switches to it. Games the session cannot switch to are disabled.
import { until } from "@vueuse/core";
import { computed, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type { SwapCandidate } from "@/app/islands/streaming/api";
import { useGameSwapCandidates } from "@/app/islands/streaming/composables/useGameSwapCandidates";
import storeAuth from "@/app/stores/auth";
import storeCollections from "@/app/stores/collections";
import { RButton, RDialog, RSelect } from "@/lib";

const props = defineProps<{
  platform: string;
  container: string | null;
  claimedAt: string | null;
  /** The game running now. It is never offered, even by a list read before a swap. */
  currentRom: number | null;
  /** True while a swap runs, so the picker cannot start a second one. */
  busy?: boolean;
}>();

const open = defineModel<boolean>({ required: true });
const emit = defineEmits<{
  (e: "swap", romId: number, platform: string, romName: string | null): void;
}>();

const { t } = useI18n();
const collectionsStore = storeCollections();
const auth = storeAuth();
const selected = ref<number | null>(null);

// True once the collection list has loaded, so a remembered ID can be checked.
const collectionsReady = ref(false);

/** Loads the collection list. With `fresh`, it reads the list again even if one is cached.
 *
 * Returns:
 *   Whether the store now holds a list read from the server.
 */
async function loadCollections(fresh: boolean): Promise<boolean> {
  if (!fresh && collectionsStore.allCollections.length > 0) return true;
  try {
    // While a fetch runs, fetchCollections returns [] at once, so wait until none
    // runs. A fresh read then fetches again, since the one it waited for may have
    // failed.
    while (collectionsStore.fetchingCollections) {
      await until(() => collectionsStore.fetchingCollections).toBe(false);
      if (!fresh && collectionsStore.allCollections.length > 0) return true;
    }
    await collectionsStore.fetchCollections();
    return true;
  } catch {
    // Without the list nothing can be checked, and the select stays empty.
    return false;
  }
}

// A chosen game lasts for one opening; the next opening starts empty, even after
// a swap. If the first load failed, opening again reads the collection list.
watch(open, (isOpen) => {
  if (!isOpen) {
    selected.value = null;
    return;
  }
  if (!collectionsReady.value) {
    void loadCollections(false).then((ok) => {
      if (ok) collectionsReady.value = true;
    });
  }
});

onMounted(async () => {
  if (await loadCollections(false)) collectionsReady.value = true;
});

const collectionItems = computed(() =>
  collectionsStore.allCollections
    // The swap route accepts only the host's own collections and public ones, so
    // it would always refuse a collection the host can only edit.
    .filter(
      (c) =>
        !c.is_favorite && (c.user_id === auth.user?.id || c.is_public === true),
    )
    .map((c) => ({ title: c.name, value: c.id })),
);

const { collectionId, candidates, loading, failed, unsupported, refused } =
  useGameSwapCandidates(open, () => ({
    platform: props.platform,
    container: props.container,
    claimedAt: props.claimedAt,
  }));

// Forget a remembered collection only when the list no longer offers it. If the
// route refuses a collection the list still offers, the claim is the problem.
watch(
  [collectionsReady, collectionItems, collectionId],
  ([ready, items, id]) => {
    if (ready && id !== null && !items.some((c) => c.value === id)) {
      collectionId.value = null;
    }
  },
  { immediate: true },
);

// A refusal may mean the collection was deleted or made private elsewhere,
// so read the list again before choosing what to tell the host.
watch(refused, async (isRefused) => {
  if (!isRefused) return;
  collectionsReady.value = false;
  if (await loadCollections(true)) collectionsReady.value = true;
});

type SwapReason = NonNullable<SwapCandidate["reason"]>;

// `current_game` is never listed, so it needs no text.
const REASONS: Record<Exclude<SwapReason, "current_game">, string> = {
  not_on_this_station: "play.swap-reason-station",
  hidden_from_guests: "play.swap-reason-guests",
  emulator_cannot_swap: "play.swap-reason-emulator",
};

function reasonText(reason: SwapCandidate["reason"]): string {
  if (!reason || reason === "current_game") return "";
  return t(REASONS[reason]);
}

// The current game is never listed. A list read before a swap still offers the
// game the swap moved to, so that game is dropped too.
const listed = computed(() =>
  candidates.value.filter(
    (c) => c.reason !== "current_game" && c.rom_id !== props.currentRom,
  ),
);
const offered = computed(() => listed.value.filter((c) => c.swappable));

const gameItems = computed(() =>
  listed.value.map((c) => ({
    title: c.swappable ? c.name : `${c.name} (${reasonText(c.reason)})`,
    value: c.rom_id,
    disabled: !c.swappable,
  })),
);

// When the emulator cannot swap games, the whole picker is disabled and shows why.
const pickerReason = computed(() => {
  if (unsupported.value) return t("play.swap-unsupported");
  const blocked = listed.value.find((c) => c.reason === "emulator_cannot_swap");
  return blocked ? reasonText(blocked.reason) : "";
});

// The chosen game reads as unset once a refresh removes or disables it.
const pick = computed({
  get: () =>
    selected.value !== null &&
    offered.value.some((c) => c.rom_id === selected.value)
      ? selected.value
      : null,
  set: (v: number | null) => {
    selected.value = v;
  },
});

// Random needs at least two games to choose from.
const randomEnabled = computed(
  () => offered.value.length > 1 && !pickerReason.value && !props.busy,
);

function pickRandom(): void {
  const pool = offered.value;
  if (pool.length < 2) return;
  const choice = pool[Math.floor(Math.random() * pool.length)]!;
  // Only selects the game. The host still confirms, since a swap ends the game.
  selected.value = choice.rom_id;
}

function confirm(): void {
  if (pick.value === null || props.busy) return;
  const chosen = offered.value.find((c) => c.rom_id === pick.value);
  emit(
    "swap",
    pick.value,
    chosen?.platform ?? props.platform,
    chosen?.name ?? null,
  );
}
</script>

<template>
  <RDialog
    v-model="open"
    width="480"
    cancelable
    :cancel-disabled="busy"
    :persistent="busy"
  >
    <template #header>
      <span>{{ t("play.swap-game-title") }}</span>
    </template>
    <template #content>
      <p class="r-swap__text">{{ t("play.swap-game-text") }}</p>
      <RSelect
        v-model="collectionId"
        variant="outlined"
        density="comfortable"
        prepend-inner-icon="mdi-bookmark-box-multiple-outline"
        hide-details
        :label="t('play.swap-collection')"
        :items="collectionItems"
        :disabled="busy"
      />
      <p v-if="pickerReason" class="r-swap__reason" role="alert">
        {{ pickerReason }}
      </p>
      <p v-else-if="refused" class="r-swap__reason" role="alert">
        {{
          collectionId === null
            ? t("play.swap-candidates-refused")
            : t("play.swap-candidates-unavailable")
        }}
      </p>
      <p v-else-if="failed" class="r-swap__reason" role="alert">
        {{ t("play.swap-candidates-failed") }}
      </p>
      <RSelect
        v-model="pick"
        class="r-swap__games"
        variant="outlined"
        density="comfortable"
        prepend-inner-icon="mdi-gamepad-variant-outline"
        hide-details
        :label="t('play.swap-game')"
        :items="gameItems"
        :loading="loading"
        :disabled="collectionId === null || !!pickerReason || busy"
      />
    </template>
    <template #footer>
      <RButton
        class="r-swap__random"
        variant="outlined"
        prepend-icon="mdi-dice-multiple-outline"
        :disabled="!randomEnabled"
        @click="pickRandom"
      >
        {{ t("play.swap-random") }}
      </RButton>
      <RButton
        class="r-swap__confirm"
        color="primary"
        variant="flat"
        :loading="busy"
        :disabled="pick === null || !!pickerReason"
        @click="confirm"
      >
        {{ t("play.swap-game-confirm") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-swap__text {
  margin: 0 0 12px;
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg-secondary);
  line-height: 1.5;
}
.r-swap__games {
  margin-top: 12px;
}
.r-swap__reason {
  margin: 8px 0 0;
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg-secondary);
}
</style>
