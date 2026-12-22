<script setup lang="ts">
// MemoryCardPicker: picks which whole memory card gets hydrated onto the
// streaming container at claim (whole-card sync). Shows the user's own
// cards for this emulator, newest-first, and lets them mint a fresh named
// card inline. The selected card id rides along to claimSession.
//
// Semantics: the model is the card id, or null. Null is a valid state: when
// the user has no cards (or clears the choice) the backend picks their newest
// card for the emulator, or auto-creates a blank one at claim. So an empty
// list is not an error; it just means "a blank card will be created".
//
// Cards key HARD on `emulator` (that is what claim-time lookup uses); the
// optional `platformId` is a display/creation hint only and never scopes the
// fetch.
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import MemoryCardDialog, {
  type MemoryCardFields,
} from "@/components/Player/MemoryCardDialog.vue";
import MemoryCardManager from "@/components/Player/MemoryCardManager.vue";
import DocsLink from "@/components/shared/DocsLink.vue";
import { useFetchState } from "@/composables/useFetchState";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RDialog, RSelect } from "@/lib";
import memoryCardApi from "@/services/api/memory-card";
import { errorMessage } from "@/utils/errorMessage";

const props = defineProps<{
  emulator: string;
  platformId?: number | null;
  modelValue?: number | null;
}>();

const emit = defineEmits<{
  (e: "update:modelValue", value: number | null): void;
}>();

const { t } = useI18n();
const snackbar = useSnackbar();

// Best-effort: a failed fetch leaves the list empty (a blank card at claim)
// rather than blocking launch.
const {
  state: cards,
  isLoading: loading,
  execute: fetchCards,
} = useFetchState(
  (emulator: string) =>
    memoryCardApi.getMemoryCards({ emulator }).then(({ data }) => data),
  [],
  {
    immediate: false,
    onSuccess: () => preselect(),
    onError: (err) => {
      console.error("[memory-cards] Could not fetch cards:", err);
      cards.value = [];
      // The parent still holds whatever the last emulator selected, and
      // claiming with a card this emulator does not own is a 404.
      preselect();
    },
  },
);

const cardItems = computed(() =>
  cards.value.map((c) => ({ title: c.name, value: c.id })),
);

async function loadCards(emulator: string): Promise<void> {
  if (!emulator) return;
  await fetchCards(emulator);
}

// Keep the selection valid: clear it if the chosen card vanished, and default
// to the newest card when nothing is selected yet.
function preselect(): void {
  const current = props.modelValue;
  // Resolved in one pass off the list rather than re-read from the prop: the
  // parent has not applied an emit from this same call by the time it lands.
  const kept =
    current != null && cards.value.some((c) => c.id === current)
      ? current
      : null;
  const next = kept ?? cards.value[0]?.id ?? null;
  if (next !== current) emit("update:modelValue", next);
}

watch(() => props.emulator, loadCards, { immediate: true });

function onSelect(value: unknown): void {
  emit("update:modelValue", typeof value === "number" ? value : null);
}

// ── Create dialog ───────────────────────────────────────────────────
const showCreate = ref(false);
const creating = ref(false);

// ── Manage dialog ───────────────────────────────────────────────────
const showManage = ref(false);

function onManaged(): void {
  // A rename/share/delete happened in the manager; refresh so the select
  // reflects the change (and drops a card the user just deleted).
  void loadCards(props.emulator);
}

async function submitCreate({
  name,
  isPublic,
}: MemoryCardFields): Promise<void> {
  if (creating.value) return;
  creating.value = true;
  try {
    const { data } = await memoryCardApi.createMemoryCard({
      name,
      emulator: props.emulator,
      platform_id: props.platformId ?? null,
      is_public: isPublic,
    });
    // Newest-first, so the fresh card leads the list and becomes the choice.
    cards.value = [data, ...cards.value];
    emit("update:modelValue", data.id);
    showCreate.value = false;
    snackbar.success(t("play.memory-card-created"), { icon: "mdi-check-bold" });
  } catch (err) {
    snackbar.error(
      `${t("play.memory-card-create-failed")}: ${errorMessage(err)}`,
      {
        icon: "mdi-close-circle",
      },
    );
  } finally {
    creating.value = false;
  }
}
</script>

<template>
  <div class="r-mc-picker">
    <div class="r-mc-picker__row">
      <RSelect
        :model-value="modelValue"
        class="r-mc-picker__select"
        :items="cardItems"
        :loading="loading"
        :disabled="loading || cards.length === 0"
        variant="outlined"
        density="comfortable"
        prepend-inner-icon="mdi-sd"
        hide-details
        :label="t('play.memory-card')"
        :placeholder="
          cards.length === 0 ? t('play.no-memory-cards') : undefined
        "
        :info="t('play.memory-card-hint')"
        @update:model-value="onSelect"
      />
      <RButton
        icon="mdi-plus"
        variant="text"
        :tooltip="t('play.new-memory-card')"
        :disabled="loading"
        @click="showCreate = true"
      />
      <RButton
        icon="mdi-cog-outline"
        variant="text"
        :tooltip="t('play.manage-memory-cards')"
        :disabled="loading"
        @click="showManage = true"
      />
      <DocsLink docs="memory-cards" :topic="t('play.memory-cards')" />
    </div>

    <MemoryCardDialog
      v-model="showCreate"
      :title="t('play.create-memory-card')"
      :confirm-label="t('common.create')"
      confirm-icon="mdi-plus"
      :busy="creating"
      @submit="submitCreate"
    />

    <RDialog
      v-model="showManage"
      icon="mdi-sd"
      :width="560"
      scroll-content
      @close="showManage = false"
    >
      <template #header>
        <span>{{ t("play.manage-memory-cards") }}</span>
      </template>
      <template #content>
        <MemoryCardManager
          :emulator="emulator"
          :platform-id="platformId ?? null"
          @changed="onManaged"
        />
      </template>
      <template #footer>
        <RButton variant="text" @click="showManage = false">
          {{ t("common.close") }}
        </RButton>
      </template>
    </RDialog>
  </div>
</template>

<style scoped>
.r-mc-picker {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.r-mc-picker__row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.r-mc-picker__select {
  flex: 1 1 auto;
  min-width: 0;
}
</style>
