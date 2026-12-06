<script setup lang="ts">
// ArcadeDetails: what Arcade Database knows about a MAME romset (players,
// controls, screen, emulation status, history), credited as the service asks.
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import type { RomArcadeDBMetadata } from "@/__generated__";
import { RCollapsible, RTag } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = defineProps<{ metadata: RomArcadeDBMetadata }>();

const { t } = useI18n();

const ARCADEDB_URL = "https://adb.arcadeitalia.net";

type Tone = "success" | "warning" | "danger" | "neutral";
type Fact = { key: string; label: string; value: string; tone?: Tone };

// MAME's driver status, which Arcade Database sends in upper case.
const EMULATION_STATUS: Record<string, { labelKey: string; tone: Tone }> = {
  good: { labelKey: "rom.arcade-emulation-good", tone: "success" },
  imperfect: { labelKey: "rom.arcade-emulation-imperfect", tone: "warning" },
  preliminary: { labelKey: "rom.arcade-emulation-preliminary", tone: "danger" },
};

const ORIENTATION_KEYS: Record<string, string> = {
  horizontal: "rom.arcade-orientation-horizontal",
  vertical: "rom.arcade-orientation-vertical",
};

// nplayers.ini notation: "1P", "2P sim" (simultaneous), "2P alt" (alternating).
const PLAYER_MODE = /^(\d+)P(?:\s+(sim|alt))?$/i;

function playerMode(mode: string): string {
  const match = PLAYER_MODE.exec(mode.trim());
  if (!match) return mode;
  const n = Number(match[1]);
  const kind = match[2]?.toLowerCase();
  if (kind === "alt") return t("rom.arcade-players-alt", { n }, n);
  if (kind === "sim") return t("rom.arcade-players-sim", { n }, n);
  return t("rom.arcade-players-n", { n }, n);
}

const facts = computed<Fact[]>(() => {
  const m = props.metadata;
  const out: Fact[] = [];

  const players = m.player_modes
    ? m.player_modes.split("/").map(playerMode).join(" / ")
    : m.players
      ? t("rom.arcade-players-n", { n: m.players }, m.players)
      : "";
  if (players) {
    out.push({ key: "players", label: t("rom.player-count"), value: players });
  }

  const controls = [
    m.controls,
    m.buttons ? t("rom.arcade-buttons-n", { n: m.buttons }, m.buttons) : "",
  ].filter(Boolean);
  if (controls.length) {
    out.push({
      key: "controls",
      label: t("rom.arcade-controls"),
      value: controls.join(" · "),
    });
  }

  const orientation = m.screen_orientation
    ? ORIENTATION_KEYS[m.screen_orientation.toLowerCase()]
    : undefined;
  const screen = [
    orientation ? t(orientation) : m.screen_orientation,
    m.screen_resolution,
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

  if (m.mame_version) {
    out.push({
      key: "mame",
      label: t("rom.arcade-mame-version"),
      value: m.mame_version,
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
const sourceUrl = computed(() => props.metadata.arcadedb_url || ARCADEDB_URL);
</script>

<template>
  <div v-bind="$attrs" class="arcade-details">
    <dl v-if="facts.length" class="arcade-details__facts">
      <div v-for="fact in facts" :key="fact.key" class="arcade-details__fact">
        <dt class="arcade-details__label">{{ fact.label }}</dt>
        <dd class="arcade-details__value">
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

    <RCollapsible
      v-if="history"
      :title="t('rom.arcade-history')"
      icon="mdi-book-open-page-variant-outline"
    >
      <div class="arcade-details__history">
        <p class="arcade-details__history-text">{{ history }}</p>
        <p v-if="historyCopyright" class="arcade-details__copyright">
          {{ historyCopyright }}
        </p>
      </div>
    </RCollapsible>

    <i18n-t keypath="rom.arcade-credit" tag="p" class="arcade-details__credit">
      <template #source>
        <a
          class="arcade-details__credit-link"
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
.arcade-details {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-width: 720px;
}

.arcade-details__facts {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 12px 20px;
  margin: 0;
  padding: 14px 16px;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
}

.arcade-details__fact {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.arcade-details__label {
  font-size: 10px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.07em;
  text-transform: uppercase;
  color: var(--r-color-fg-faint);
}

.arcade-details__value {
  margin: 0;
  font-size: 13px;
  color: var(--r-color-fg);
  overflow-wrap: anywhere;
}

.arcade-details__history {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 4px 16px 16px;
}

.arcade-details__history-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--r-color-fg-secondary);
  white-space: pre-line;
}

/* The history's source asks for its copyright line under the text. */
.arcade-details__copyright {
  margin: 0;
  font-size: 11.5px;
  color: var(--r-color-fg-faint);
  white-space: pre-line;
}

.arcade-details__credit {
  margin: 0;
  font-size: 11.5px;
  font-style: italic;
  color: var(--r-color-fg-faint);
}

.arcade-details__credit-link {
  color: inherit;
  text-decoration: underline;
  text-decoration-color: var(--r-color-border-strong);
  text-underline-offset: 2px;
}
.arcade-details__credit-link:hover {
  color: var(--r-color-fg-secondary);
}
</style>
