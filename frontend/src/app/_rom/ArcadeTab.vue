<script setup lang="ts">
// ArcadeTab: what Arcade Database knows about a MAME romset (controls,
// screen, emulation status, history), credited as the service asks.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import type { RomArcadeDBMetadata } from "@/__generated__";
import { webUrl } from "@/app/utils/externalUrl";
import { METADATA_PROVIDER_INFO } from "@/app/utils/metadataProviderInfo";
import { RIcon, RTag, type RTagTone } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = defineProps<{ metadata: RomArcadeDBMetadata }>();

const { t } = useI18n();

const ARCADEDB_URL = METADATA_PROVIDER_INFO.find(
  (info) => info.key === "arcadedb",
)?.website;

type Fact = { key: string; label: string; value: string; tone?: RTagTone };

// MAME's driver status, which Arcade Database sends in upper case.
const EMULATION_STATUS: Record<string, { labelKey: string; tone: RTagTone }> = {
  good: { labelKey: "rom.arcade-emulation-good", tone: "success" },
  imperfect: { labelKey: "rom.arcade-emulation-imperfect", tone: "warning" },
  preliminary: { labelKey: "rom.arcade-emulation-preliminary", tone: "danger" },
};

// One screen in MAME's notation, like "384x224px @59.637405Hz R270"; the
// rotation repeats the orientation, so it is dropped.
const SCREEN_MODE = /(\d+)x(\d+)px\s*@\s*([\d.]+)\s*Hz/gi;

function screenModes(resolution: string): string {
  const modes = [...resolution.matchAll(SCREEN_MODE)].map(
    ([, width, height, hz]) =>
      `${width}×${height} · ${Number(hz).toFixed(2)} Hz`,
  );
  return modes.length ? modes.join(", ") : resolution;
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const facts = computed<Fact[]>(() => {
  const m = props.metadata;
  const out: Fact[] = [];

  const controls = [
    m.controls ? capitalize(m.controls) : "",
    m.buttons ? t("rom.arcade-buttons-n", { n: m.buttons }, m.buttons) : "",
  ].filter(Boolean);
  if (controls.length) {
    out.push({
      key: "controls",
      label: t("rom.arcade-controls"),
      value: controls.join(" · "),
    });
  }

  const screen = [
    m.screen_orientation,
    m.screen_resolution ? screenModes(m.screen_resolution) : "",
  ].filter(Boolean);
  if (screen.length) {
    out.push({
      key: "screen",
      label: t("rom.arcade-screen"),
      value: screen.join(" · "),
    });
  }

  if (m.emulation_status) {
    const status = EMULATION_STATUS[m.emulation_status.toLowerCase()];
    out.push({
      key: "emulation",
      label: t("rom.arcade-emulation"),
      value: status ? t(status.labelKey) : m.emulation_status,
      tone: status?.tone ?? "neutral",
    });
  }

  if (m.parent) {
    out.push({
      key: "parent",
      label: t("rom.arcade-parent"),
      value: m.parent,
    });
  }

  return out;
});

const history = computed(() => props.metadata.history?.trim() ?? "");
const historyCopyright = computed(
  () =>
    props.metadata.history_copyright_long?.trim() ||
    props.metadata.history_copyright_short?.trim() ||
    "",
);
const sourceUrl = computed(
  () => webUrl(props.metadata.arcadedb_url) ?? ARCADEDB_URL,
);
</script>

<template>
  <div v-bind="$attrs" class="arcade-tab">
    <div
      class="arcade-tab__body"
      :class="{ 'arcade-tab__body--split': facts.length && history }"
    >
      <dl v-if="facts.length" class="arcade-tab__facts">
        <div v-for="fact in facts" :key="fact.key" class="arcade-tab__fact">
          <dt class="arcade-tab__label">{{ fact.label }}</dt>
          <dd class="arcade-tab__value">
            <RTag
              v-if="fact.tone"
              :tone="fact.tone"
              size="small"
              :text="fact.value"
            />
            <template v-else>{{ fact.value }}</template>
          </dd>
        </div>
      </dl>

      <section v-if="history" class="arcade-tab__history">
        <h4 class="arcade-tab__heading">
          <RIcon icon="mdi-book-open-page-variant-outline" size="14" />
          {{ t("rom.arcade-history") }}
        </h4>
        <p class="arcade-tab__history-text">{{ history }}</p>
        <p v-if="historyCopyright" class="arcade-tab__copyright">
          {{ historyCopyright }}
        </p>
      </section>
    </div>

    <i18n-t keypath="rom.arcade-credit" tag="p" class="arcade-tab__credit">
      <template #source>
        <a
          class="arcade-tab__credit-link"
          :href="sourceUrl"
          target="_blank"
          rel="noopener"
          >Arcade Database</a
        >
      </template>
    </i18n-t>
  </div>
</template>

<style scoped>
.arcade-tab {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.arcade-tab__body {
  display: grid;
  gap: 24px;
  align-items: start;
}

.arcade-tab__body--split {
  grid-template-columns: minmax(220px, 300px) minmax(0, 1fr);
}

html[data-bp~="sm-and-down"] .arcade-tab__body--split {
  grid-template-columns: minmax(0, 1fr);
}

.arcade-tab__facts {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin: 0;
  padding: 16px;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
}

.arcade-tab__fact {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.arcade-tab__label {
  font-size: 10px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.07em;
  text-transform: uppercase;
  color: var(--r-color-fg-faint);
}

.arcade-tab__value {
  margin: 0;
  font-size: 13px;
  color: var(--r-color-fg);
  overflow-wrap: anywhere;
}

.arcade-tab__history {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  max-width: 72ch;
}

.arcade-tab__heading {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--r-color-fg-faint);
}

.arcade-tab__history-text {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--r-color-fg-secondary);
  white-space: pre-line;
}

/* The history's source asks for its copyright line under the text. */
.arcade-tab__copyright {
  margin: 0;
  font-size: 11.5px;
  color: var(--r-color-fg-faint);
  white-space: pre-line;
}

.arcade-tab__credit {
  margin: 0;
  font-size: 11.5px;
  font-style: italic;
  color: var(--r-color-fg-faint);
}

.arcade-tab__credit-link {
  color: inherit;
  text-decoration: underline;
  text-decoration-color: var(--r-color-border-strong);
  text-underline-offset: 2px;
}
.arcade-tab__credit-link:hover {
  color: var(--r-color-fg-secondary);
}
</style>
