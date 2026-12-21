<script setup lang="ts">
// LockFieldsDialog: locks or unlocks fields in bulk on the gallery selection
// or on every ROM of a platform, through `POST /roms/locks`.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { LockableField } from "@/__generated__";
import LockFieldToggles from "@/components/EditRom/LockFieldToggles.vue";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RDialog } from "@/lib";
import romApi from "@/services/api/rom";
import type { Events } from "@/types/emitter";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const snackbar = useSnackbar();
const show = ref(false);
const target = ref<Events["showLockFieldsDialog"] | null>(null);
const fields = ref<LockableField[]>([]);
// Which button is running, so only that one spins.
const pending = ref<"lock" | "unlock" | null>(null);
const canApply = computed(
  () => fields.value.length > 0 && pending.value === null,
);

useEmitterEvent("showLockFieldsDialog", (next) => {
  target.value = next;
  fields.value = [];
  show.value = true;
});

const hint = computed(() => {
  const value = target.value;
  if (!value) return "";
  return "romIds" in value
    ? t("rom.lock-fields-selection", { n: value.romIds.length })
    : t("rom.lock-fields-platform");
});

async function apply(locked: boolean) {
  const value = target.value;
  if (!value || !canApply.value) return;
  pending.value = locked ? "lock" : "unlock";
  try {
    const { data } = await romApi.setRomLocks({
      fields: fields.value,
      locked,
      ...("romIds" in value
        ? { romIds: value.romIds }
        : { platformId: value.platformId }),
    });
    snackbar.success(
      t(locked ? "rom.lock-fields-success" : "rom.unlock-fields-success", {
        n: data.successful_items,
      }),
      { icon: locked ? "mdi-lock" : "mdi-lock-open-variant-outline" },
    );
    show.value = false;
  } catch (error) {
    console.error(error);
    snackbar.error(t("rom.lock-fields-failed"), { icon: "mdi-close-circle" });
  } finally {
    pending.value = null;
  }
}
</script>

<template>
  <RDialog
    v-model="show"
    icon="mdi-lock-outline"
    width="560"
    cancelable
    :cancel-disabled="pending !== null"
  >
    <template #header>
      <span>{{ t("rom.lock-fields") }}</span>
    </template>
    <template #content>
      <div class="r-lock-fields">
        <p class="r-lock-fields__hint">{{ hint }}</p>
        <LockFieldToggles
          v-model="fields"
          :aria-label="t('rom.locked-fields')"
          :disabled="pending !== null"
        />
        <p class="r-lock-fields__hint">{{ t("rom.locked-fields-hint") }}</p>
      </div>
    </template>
    <template #footer>
      <RButton
        variant="outlined"
        prepend-icon="mdi-lock-open-variant-outline"
        :loading="pending === 'unlock'"
        :disabled="!canApply"
        @click="apply(false)"
      >
        {{ t("rom.unlock") }}
      </RButton>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-lock"
        :loading="pending === 'lock'"
        :disabled="!canApply"
        @click="apply(true)"
      >
        {{ t("rom.lock") }}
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
</style>
