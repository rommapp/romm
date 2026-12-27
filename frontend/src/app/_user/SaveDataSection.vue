<script setup lang="ts">
// Downloads all of the signed-in user's save data. It uses a plain link so
// the browser streams the zip to disk instead of holding it in memory.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import SettingsSection from "@/app/components/Settings/SettingsSection.vue";
import storeAuth from "@/app/stores/auth";
import { RButton } from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const auth = storeAuth();
const canRead = computed(() => auth.scopes.includes("assets.read"));
</script>

<template>
  <SettingsSection
    v-if="canRead"
    :title="t('rom.save-data')"
    icon="mdi-content-save-outline"
  >
    <div class="r-save-data">
      <p class="r-save-data__description">
        {{ t("settings.save-data-description") }}
      </p>
      <RButton
        variant="outlined"
        size="small"
        prepend-icon="mdi-download"
        href="/api/export/save-data"
        download
      >
        {{ t("common.download") }}
      </RButton>
    </div>
  </SettingsSection>
</template>

<style scoped>
.r-save-data {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-3);
  padding: 14px 16px;
}

.r-save-data__description {
  flex: 1 1 240px;
  margin: 0;
  color: var(--r-color-fg-muted);
}
</style>
