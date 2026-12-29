<script setup lang="ts">
import { useI18n } from "vue-i18n";
import type {
  HashMatcher,
  HashMatcherKey,
} from "@/app/composables/useScanProviders";
import { RAvatar, RSwitch, RTooltip } from "@/lib";

defineProps<{
  matchers: HashMatcher[];
  isOn: (matcher: HashMatcher) => boolean;
}>();
const emit = defineEmits<{
  toggle: [value: HashMatcherKey, next: boolean];
}>();

const { t } = useI18n();

function tipText(matcher: HashMatcher): string {
  return matcher.blockedReason
    ? `${matcher.name}: ${matcher.blockedReason}`
    : matcher.name;
}
</script>

<template>
  <div
    class="r-hash-matchers"
    role="group"
    :aria-label="t('scan.hash-matchers')"
  >
    <RTooltip
      v-for="matcher in matchers"
      :key="matcher.value"
      :text="tipText(matcher)"
      location="bottom"
      :open-on-tap="!matcher.switchEnabled"
    >
      <template #activator="{ props: tipProps }">
        <div
          v-bind="tipProps"
          :tabindex="matcher.switchEnabled ? undefined : 0"
          :role="matcher.switchEnabled ? undefined : 'group'"
          :aria-label="matcher.switchEnabled ? undefined : tipText(matcher)"
          class="r-hash-matchers__matcher"
          :class="{
            'r-hash-matchers__matcher--off': !matcher.switchEnabled,
          }"
        >
          <RAvatar
            :image="matcher.logo"
            size="16"
            rounded="sm"
            class="r-hash-matchers__logo"
          />
          <RSwitch
            :model-value="isOn(matcher)"
            :disabled="!matcher.switchEnabled"
            :aria-label="matcher.name"
            class="r-hash-matchers__switch"
            @update:model-value="(v) => emit('toggle', matcher.value, v)"
          />
        </div>
      </template>
    </RTooltip>
  </div>
</template>

<style scoped>
.r-hash-matchers {
  display: flex;
  flex-direction: row;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  align-self: flex-start;
}
.r-hash-matchers__matcher {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border-radius: var(--r-radius-pill);
  background: var(--r-color-surface);
  border: 1px solid var(--r-color-border);
}
.r-hash-matchers__matcher--off {
  opacity: var(--r-opacity-inactive);
}
/* A disabled button swallows taps, so let them reach the pill's tooltip. */
.r-hash-matchers__matcher--off .r-hash-matchers__switch {
  pointer-events: none;
}
.r-hash-matchers__logo {
  background: var(--r-color-bg-elevated);
  flex-shrink: 0;
}
</style>
