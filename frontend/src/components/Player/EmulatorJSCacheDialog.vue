<script setup lang="ts">
// v2 EmulatorJSCacheDialog: confirmation for clearing the EJS IndexedDB
// caches (saves, states, and downloads, including the one an older build left). Emitter-driven.
import { ref } from "vue";
import { useI18n } from "vue-i18n";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { RButton, RDialog, RIcon } from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const show = ref(false);

const openHandler = () => {
  show.value = true;
};
useEmitterEvent("openEmulatorJSCacheDialog", openHandler);

function clearIndexDB() {
  window.indexedDB.deleteDatabase("/data/saves");
  window.indexedDB.deleteDatabase("EmulatorJS-roms");
  window.indexedDB.deleteDatabase("EmulatorJS-bios");
  window.indexedDB.deleteDatabase("EmulatorJS-core");
  window.indexedDB.deleteDatabase("EmulatorJS-states");
  window.indexedDB.deleteDatabase("EmulatorJS-Cache");
  closeDialog();
}

function closeDialog() {
  show.value = false;
}
</script>

<template>
  <RDialog
    v-model="show"
    icon="mdi-database-remove"
    width="480"
    cancelable
    @close="closeDialog"
  >
    <template #header>
      <span>{{ t("play.clear-cache") }}</span>
    </template>
    <template #content>
      <div class="r-clear-cache">
        <div class="r-clear-cache__icon">
          <RIcon icon="mdi-alert-octagon-outline" size="36" />
        </div>
        <h2 class="r-clear-cache__title">
          {{ t("play.clear-cache-title") }}
        </h2>
        <p class="r-clear-cache__warn">
          {{ t("play.clear-cache-warning") }}
        </p>
        <p class="r-clear-cache__desc">
          {{ t("play.clear-cache-description") }}
        </p>
      </div>
    </template>
    <template #footer>
      <RButton
        variant="translucent"
        color="error"
        prepend-icon="mdi-database-remove"
        @click="clearIndexDB"
      >
        {{ t("common.confirm") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-clear-cache {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 8px 4px;
  gap: 10px;
}

.r-clear-cache__icon {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: color-mix(
    in srgb,
    var(--r-color-status-base-danger) 14%,
    transparent
  );
  color: var(--r-color-danger-fg);
  display: grid;
  place-items: center;
  margin-bottom: 4px;
}

.r-clear-cache__title {
  margin: 0;
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
}

.r-clear-cache__warn {
  margin: 0;
  color: var(--r-color-danger-fg);
  font-weight: var(--r-font-weight-semibold);
  font-size: 13px;
}

.r-clear-cache__desc {
  margin: 0;
  color: var(--r-color-fg-secondary);
  font-size: 13px;
  line-height: 1.5;
  max-width: 360px;
}
</style>
