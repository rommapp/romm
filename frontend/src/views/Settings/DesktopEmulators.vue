<script setup lang="ts">
// DesktopEmulators: which emulator the desktop shell launches each platform
// with, on this computer, and why. Shown only inside the shell.
//
// The shell owns the answer and this page only asks and tells: it never sends a
// path or a command, just the id of the emulator the user picked, so choosing
// something here cannot make the shell run anything its own config does not
// already allow. A hand-written row in the shell's config file outranks a pick,
// so such a platform is shown as locked rather than offering a choice that
// would do nothing.
import { storeToRefs } from "pinia";
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import SettingsSection from "@/components/Settings/SettingsSection.vue";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RButton,
  RChip,
  RSegmentedControl,
  RSelect,
  RTable,
  type RTableColumn,
} from "@/lib";
import {
  canManageEmulators,
  chooseEmulatorFolder,
  fetchEmulatorOverview,
  locateRetroArch,
  rescanEmulators,
  openNativeSettings,
  setPlatformEmulator,
} from "@/services/native";
import storeConfig from "@/stores/config";
import storeHeartbeat from "@/stores/heartbeat";
import { useNativeStore } from "@/stores/native";
import storePlatforms from "@/stores/platforms";
import type {
  EmulatorOption,
  EmulatorOverview,
  EmulatorStatus,
  PlatformEmulatorOverview,
} from "@/types/rommNative";
import { getSupportedEJSCores, resolvePlatformSlug } from "@/utils";
import {
  availabilityKey,
  choiceForOption,
  explain,
  isCustomized,
  needsAttention,
  optionName,
  statusOf,
} from "@/utils/emulatorSettings";

type Filter = "all" | "attention" | "custom";

interface Row {
  slug: string;
  name: string;
  overview: PlatformEmulatorOverview;
}

const AUTO = "auto";

const { t } = useI18n();
const snackbar = useSnackbar();
const platformsStore = storePlatforms();
const configStore = storeConfig();
const heartbeatStore = storeHeartbeat();
const nativeStore = useNativeStore();
const { filledPlatforms } = storeToRefs(platformsStore);

const overview = ref<EmulatorOverview | null>(null);
const loading = ref(true);
const failed = ref(false);
const filter = ref<Filter>("all");
// The platform whose pick is being saved, so its control reads as busy.
const saving = ref<string | null>(null);

// The same questions the library asks the shell, so the page and a launch agree
// about which cores a platform has.
const queries = computed(() =>
  filledPlatforms.value.map((platform) => {
    const slug = platform.slug.toLowerCase();
    return {
      platformSlug: slug,
      cores: getSupportedEJSCores(
        resolvePlatformSlug(slug, configStore.config),
        heartbeatStore.value.EMULATION,
      ),
    };
  }),
);

async function load(): Promise<void> {
  loading.value = true;
  const answer = await fetchEmulatorOverview(queries.value);
  failed.value = answer === null;
  if (answer) overview.value = answer;
  loading.value = false;
}

onMounted(async () => {
  await platformsStore.fetchPlatforms();
  await load();
});

const rows = computed<Row[]>(() => {
  const answers = overview.value?.platforms;
  if (!answers) return [];
  return filledPlatforms.value.flatMap((platform) => {
    const slug = platform.slug.toLowerCase();
    const answer = answers[slug];
    return answer
      ? [{ slug, name: platform.display_name, overview: answer }]
      : [];
  });
});

const visibleRows = computed(() =>
  rows.value.filter((row) => {
    if (filter.value === "attention") return needsAttention(row.overview);
    if (filter.value === "custom") return isCustomized(row.overview);
    return true;
  }),
);

const filterItems = computed(() => [
  { id: "all" as const, label: t("common.all"), badge: rows.value.length },
  {
    id: "attention" as const,
    label: t("settings.desktop-emulators-filter-attention"),
    badge: rows.value.filter((row) => needsAttention(row.overview)).length,
  },
  {
    id: "custom" as const,
    label: t("settings.desktop-emulators-filter-custom"),
    badge: rows.value.filter((row) => isCustomized(row.overview)).length,
  },
]);

const columns = computed<RTableColumn[]>(() => [
  {
    key: "platform",
    label: t("common.platform"),
    width: "minmax(0, 1fr)",
    skeletonWidth: 120,
  },
  {
    key: "launcher",
    label: t("settings.desktop-emulators-col-launches-with"),
    width: "minmax(0, 2fr)",
    skeletonWidth: 220,
  },
  {
    key: "status",
    label: t("platform.status"),
    width: "190px",
    skeletonWidth: 100,
  },
]);

interface SelectItem {
  value: string;
  title: string;
}

function optionTitle(option: EmulatorOption): string {
  const note = availabilityKey(option);
  return note ? `${optionName(option)} (${t(note)})` : optionName(option);
}

function itemsFor(row: Row): SelectItem[] {
  const { selected, source } = row.overview;
  // Auto names what it would pick, so the first entry already answers "what
  // happens if I leave this alone".
  const autoTitle =
    source === "auto" && selected
      ? t("settings.desktop-emulators-auto-using", {
          emulator: optionName(selected),
        })
      : t("settings.desktop-emulators-auto");
  return [
    { value: AUTO, title: autoTitle },
    ...row.overview.options.map((option) => ({
      value: option.id,
      title: optionTitle(option),
    })),
  ];
}

/** A row in the config file leaves nothing to choose. */
function isLocked(row: Row): boolean {
  return (
    row.overview.source === "config-row" && row.overview.options.length === 0
  );
}

function valueFor(row: Row): string {
  return row.overview.chosen ?? AUTO;
}

function explanationFor(row: Row): string {
  const { key, params } = explain(row.overview);
  return t(key, params);
}

async function onPick(row: Row, value: string | undefined): Promise<void> {
  if (!value || value === valueFor(row)) return;
  const option = row.overview.options.find((entry) => entry.id === value);
  const choice =
    value === AUTO ? null : option ? choiceForOption(option) : null;
  if (value !== AUTO && !choice) return;

  saving.value = row.slug;
  const saved = await setPlatformEmulator(row.slug, choice);
  saving.value = null;
  if (!saved) {
    snackbar.error(t("settings.desktop-emulators-save-failed"));
    await load();
    return;
  }
  await load();
  // The library's Play buttons read the shell's answer, so refresh theirs too.
  await nativeStore.probe([row.slug], { force: true });
}

async function onRescan(): Promise<void> {
  await rescanEmulators();
  await load();
  await nativeStore.probe(
    rows.value.map((row) => row.slug),
    { force: true },
  );
}

async function onLocateRetroArch(): Promise<void> {
  if (await locateRetroArch()) await onRescan();
}

async function onChooseFolder(): Promise<void> {
  if (await chooseEmulatorFolder()) await onRescan();
}

async function onOpenConfig(): Promise<void> {
  if (!(await openNativeSettings())) {
    snackbar.error(t("settings.open-shell-settings-failed"));
  }
}

function howKey(emulator: EmulatorStatus): string | null {
  if (emulator.how === "folder")
    return "settings.desktop-emulators-found-folder";
  if (emulator.how === "standard")
    return "settings.desktop-emulators-found-standard";
  return null;
}
</script>

<template>
  <div v-if="canManageEmulators()" class="r-section-stack">
    <p class="r-emulators__intro">
      {{ t("settings.desktop-emulators-description") }}
    </p>

    <p v-if="failed" class="r-emulators__error" role="alert">
      {{ t("settings.desktop-emulators-load-failed") }}
    </p>

    <SettingsSection
      :title="t('settings.desktop-emulators-installed')"
      icon="mdi-controller"
    >
      <template #header-actions>
        <div class="r-emulators__header-actions">
          <RButton
            v-if="overview?.canChooseFolder"
            variant="text"
            size="small"
            prepend-icon="mdi-folder-search-outline"
            @click="onChooseFolder"
          >
            {{ t("settings.desktop-emulators-choose-folder") }}
          </RButton>
          <RButton
            variant="text"
            size="small"
            prepend-icon="mdi-refresh"
            :loading="loading"
            @click="onRescan"
          >
            {{ t("settings.desktop-emulators-rescan") }}
          </RButton>
        </div>
      </template>

      <ul class="r-emulators__grid">
        <li
          v-for="emulator in overview?.emulators ?? []"
          :key="emulator.id"
          class="r-emulators__card"
        >
          <div class="r-emulators__card-head">
            <span class="r-emulators__card-name">{{ emulator.label }}</span>
            <RChip
              size="x-small"
              :color="emulator.found ? 'success' : 'warning'"
            >
              {{
                emulator.found
                  ? t("settings.desktop-emulators-status-ready")
                  : t("settings.desktop-emulators-not-found")
              }}
            </RChip>
          </div>
          <span v-if="howKey(emulator)" class="r-emulators__meta">
            {{ t(howKey(emulator) as string) }}
          </span>
          <span v-if="emulator.path" class="r-emulators__path">
            {{ emulator.path }}
          </span>
          <span
            v-if="
              emulator.id === 'retroarch' && emulator.coreCount !== undefined
            "
            class="r-emulators__meta"
          >
            {{
              t("settings.desktop-emulators-cores-installed", {
                count: emulator.coreCount,
              })
            }}
          </span>
          <div
            v-if="emulator.id === 'retroarch'"
            class="r-emulators__card-actions"
          >
            <RButton variant="outlined" size="small" @click="onLocateRetroArch">
              {{ t("settings.desktop-emulators-locate-retroarch") }}
            </RButton>
          </div>
        </li>
      </ul>
    </SettingsSection>

    <SettingsSection
      :title="t('common.platforms')"
      icon="mdi-gamepad-variant-outline"
    >
      <template #header-actions>
        <RSegmentedControl
          v-model="filter"
          :items="filterItems"
          size="x-small"
        />
      </template>

      <RTable
        :columns="columns"
        :items="visibleRows"
        :item-key="(r) => (r as Row).slug"
        :loading="loading && rows.length === 0"
        empty-icon="mdi-gamepad-variant-outline"
        :empty-message="t('settings.desktop-emulators-empty')"
      >
        <template #cell.platform="{ row }">
          <span class="r-emulators__platform">{{ (row as Row).name }}</span>
        </template>
        <template #cell.launcher="{ row }">
          <div class="r-emulators__launcher">
            <RSelect
              :model-value="valueFor(row as Row)"
              :items="itemsFor(row as Row)"
              item-title="title"
              item-value="value"
              density="compact"
              hide-details
              :disabled="isLocked(row as Row) || saving === (row as Row).slug"
              :loading="saving === (row as Row).slug"
              :aria-label="
                t('settings.desktop-emulators-select-label', {
                  platform: (row as Row).name,
                })
              "
              @update:model-value="
                (value: string | undefined) => onPick(row as Row, value)
              "
            />
            <span class="r-emulators__meta">{{
              explanationFor(row as Row)
            }}</span>
            <RButton
              v-if="isLocked(row as Row)"
              variant="text"
              size="x-small"
              class="r-emulators__config-link"
              @click="onOpenConfig"
            >
              {{ t("settings.open-shell-settings") }}
            </RButton>
          </div>
        </template>
        <template #cell.status="{ row }">
          <RChip size="small" :color="statusOf((row as Row).overview).tone">
            {{ t(statusOf((row as Row).overview).key) }}
          </RChip>
        </template>
      </RTable>
    </SettingsSection>
  </div>
</template>

<style scoped>
.r-emulators__intro {
  margin: 0;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}

.r-emulators__error {
  margin: 0;
  color: var(--r-color-danger-fg, var(--r-color-danger));
  font-size: var(--r-font-size-sm);
}

.r-emulators__header-actions {
  display: flex;
  gap: var(--r-space-2);
  margin-inline-start: auto;
}

.r-emulators__grid {
  list-style: none;
  margin: 0;
  padding: var(--r-space-3);
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: var(--r-space-3);
}

.r-emulators__card {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-1);
  min-width: 0;
  padding: var(--r-space-3);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
}

.r-emulators__card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--r-space-2);
}

.r-emulators__card-name {
  font-weight: var(--r-font-weight-semibold);
}

.r-emulators__card-actions {
  margin-top: var(--r-space-2);
}

.r-emulators__meta {
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-xs);
}

.r-emulators__path {
  color: var(--r-color-fg-secondary);
  font-family: ui-monospace, Menlo, Consolas, monospace;
  font-size: var(--r-font-size-xs);
  overflow-wrap: anywhere;
}

.r-emulators__platform {
  font-weight: var(--r-font-weight-semibold);
}

.r-emulators__launcher {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--r-space-1);
  width: 100%;
  min-width: 0;
  padding-block: var(--r-space-1);
}

.r-emulators__launcher :deep(.r-select) {
  width: 100%;
}

.r-emulators__config-link {
  padding-inline: 0;
}
</style>
