<script setup lang="ts">
// SectionJumpMenu: the section list on phones and tablets, where desktop has
// the SectionStrip.
import { useI18n } from "vue-i18n";
import { RButton, RMenu, RMenuItem } from "@/lib";

interface Props {
  /** Section keys in gallery order. */
  sections: readonly string[];
  /** The section on screen, highlighted in the list. */
  current: string;
  /** Display text for a section key. */
  label: (section: string) => string;
}

defineProps<Props>();

const emit = defineEmits<{
  (e: "pick", section: string): void;
}>();

const { t } = useI18n();

// When opened from a keyboard or gamepad, focus starts on the section on screen.
const INITIAL_FOCUS = [".r-menu-item--active", ".r-menu-item"];
</script>

<template>
  <RMenu
    location="bottom end"
    :offset="8"
    width="220px"
    max-height="min(420px, 60vh)"
    sheet-on-mobile
    :initial-focus="INITIAL_FOCUS"
  >
    <template #activator="{ props: activatorProps }">
      <RButton
        v-bind="activatorProps"
        variant="outlined"
        surface
        icon="mdi-table-of-contents"
        rounded="circle"
        class="section-jump__btn"
        :aria-label="t('gallery.jump-to-section')"
        :title="t('gallery.jump-to-section')"
      />
    </template>
    <div class="section-jump__label">{{ t("gallery.jump-to-section") }}</div>
    <RMenuItem
      v-for="section in sections"
      :key="section"
      :label="label(section)"
      :variant="section === current ? 'active' : 'default'"
      :icon="section === current ? 'mdi-check' : undefined"
      :aria-current="section === current ? 'location' : undefined"
      @click="emit('pick', section)"
    />
  </RMenu>
</template>

<style scoped>
.section-jump__btn {
  flex: none;
}
.section-jump__label {
  text-transform: uppercase;
  letter-spacing: 0.08em;
  font-size: 10px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg-muted);
  padding: 4px 12px 2px;
}
</style>
