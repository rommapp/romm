<script setup lang="ts">
// LockFieldsDialog: shows which fields are locked across the gallery selection
// or a platform's ROMs, and saves the ones the user flips through `POST /roms/locks`.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { LockableField, RomLocksSummary } from "@/__generated__";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import { useEmitterEvent } from "@/app/composables/useEmitterEvent";
import { useSnackbar } from "@/app/composables/useSnackbar";
import romApi from "@/app/services/api/rom";
import type { Events } from "@/app/types/emitter";
import { RButton, RDialog } from "@/lib";

defineOptions({ inheritAttrs: false });

type LockState = "locked" | "unlocked" | "mixed";

const FIELDS: readonly { field: LockableField; labelKey: string }[] = [
  { field: "name", labelKey: "common.name" },
  { field: "summary", labelKey: "rom.summary" },
  { field: "url_cover", labelKey: "rom.cover" },
  { field: "url_screenshots", labelKey: "rom.screenshots" },
  { field: "url_manual", labelKey: "rom.manual" },
];

const ICONS: Record<LockState, string> = {
  locked: "mdi-lock",
  unlocked: "mdi-lock-open-variant-outline",
  mixed: "mdi-lock-minus-outline",
};

const { t } = useI18n();
const snackbar = useSnackbar();
const show = ref(false);
const target = ref<Events["showLockFieldsDialog"] | null>(null);
const summary = ref<RomLocksSummary | null>(null);
// The fields the user flipped, by the state Save gives them on every game.
const changes = ref<Partial<Record<LockableField, boolean>>>({});
const saving = ref(false);
const canSave = computed(
  () => Object.keys(changes.value).length > 0 && !saving.value,
);

function storedState(field: LockableField): LockState {
  const count = summary.value?.locked[field] ?? 0;
  if (count === 0) return "unlocked";
  return count === summary.value?.total ? "locked" : "mixed";
}

function state(field: LockableField): LockState {
  const change = changes.value[field];
  if (change === undefined) return storedState(field);
  return change ? "locked" : "unlocked";
}

const chips = computed(() =>
  FIELDS.map(({ field, labelKey }) => {
    const current = state(field);
    const label = t(labelKey);
    const count = {
      n: summary.value?.locked[field] ?? 0,
      total: summary.value?.total ?? 0,
    };
    return {
      field,
      label,
      icon: ICONS[current],
      active: current === "locked",
      count: current === "mixed" ? `${count.n}/${count.total}` : null,
      ariaLabel:
        current === "mixed"
          ? t("rom.locked-on-count", { field: label, ...count })
          : undefined,
    };
  }),
);

// A click locks, the next unlocks, and a mixed field then returns to mixed.
function toggle(field: LockableField) {
  const stored = storedState(field);
  const order: LockState[] =
    stored === "mixed"
      ? ["mixed", "locked", "unlocked"]
      : ["locked", "unlocked"];
  const next = order[(order.indexOf(state(field)) + 1) % order.length];
  const { [field]: _, ...rest } = changes.value;
  changes.value =
    next === stored ? rest : { ...rest, [field]: next === "locked" };
}

async function load() {
  const value = target.value;
  if (!value) return;
  summary.value = null;
  changes.value = {};
  try {
    const { data } = await romApi.getRomLocksSummary(value);
    if (target.value === value) summary.value = data;
  } catch (error) {
    console.error(error);
    if (target.value !== value) return;
    snackbar.error(t("rom.lock-fields-failed"), { icon: "mdi-close-circle" });
    show.value = false;
  }
}

useEmitterEvent("showLockFieldsDialog", (next) => {
  target.value = next;
  show.value = true;
  void load();
});

const hint = computed(() => {
  const value = target.value;
  if (!value) return "";
  return "romIds" in value
    ? t("rom.lock-fields-selection", { n: value.romIds.length })
    : t("rom.lock-fields-platform");
});

async function save() {
  const value = target.value;
  if (!value || !canSave.value) return;
  saving.value = true;
  try {
    let n = 0;
    for (const locked of [true, false]) {
      const fields = FIELDS.map(({ field }) => field).filter(
        (field) => changes.value[field] === locked,
      );
      if (!fields.length) continue;
      const { data } = await romApi.setRomLocks({ ...value, fields, locked });
      n = data.successful_items;
    }
    snackbar.success(t("rom.locked-fields-updated", { n }), {
      icon: "mdi-lock",
    });
    show.value = false;
  } catch (error) {
    console.error(error);
    snackbar.error(t("rom.lock-fields-failed"), { icon: "mdi-close-circle" });
    // One of the two requests may have gone through, so show what is stored now.
    void load();
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <RDialog
    v-model="show"
    icon="mdi-lock-outline"
    width="560"
    cancelable
    :cancel-disabled="saving"
  >
    <template #header>
      <span>{{ t("rom.lock-fields") }}</span>
    </template>
    <template #header-actions>
      <DocsLink dialog docs="locked-fields" :topic="t('rom.lock-fields')" />
    </template>
    <template #content>
      <div class="r-lock-fields">
        <p class="r-lock-fields__hint">{{ hint }}</p>
        <div
          class="r-lock-fields__chips"
          role="group"
          :aria-label="t('rom.locked-fields')"
        >
          <RButton
            v-for="chip in chips"
            :key="chip.field"
            variant="outlined"
            density="compact"
            :active="chip.active"
            :prepend-icon="chip.icon"
            :aria-label="chip.ariaLabel"
            :disabled="!summary?.total || saving"
            @click="toggle(chip.field)"
          >
            {{ chip.label }}
            <span v-if="chip.count" class="r-lock-fields__count">
              {{ chip.count }}
            </span>
          </RButton>
        </div>
        <p class="r-lock-fields__hint">{{ t("rom.locked-fields-hint") }}</p>
      </div>
    </template>
    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        :loading="saving"
        :disabled="!canSave"
        @click="save"
      >
        {{ t("common.save") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-lock-fields {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}

.r-lock-fields__hint {
  margin: 0;
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg-secondary);
}

.r-lock-fields__chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
}

.r-lock-fields__count {
  margin-inline-start: var(--r-space-1);
  font-size: var(--r-font-size-sm);
  font-variant-numeric: tabular-nums;
  color: var(--r-color-fg-muted);
}
</style>
