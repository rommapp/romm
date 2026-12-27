<script setup lang="ts">
// Scan: library scan control + live log. Two-column master/detail
// layout (mirrors MatchRomBodyList):
//
//   Left:  Config card, a glass panel with the four scan inputs
//           (platforms, providers, hash-matcher pills, scan type) plus
//           a prominent "Start scan" CTA. Inline warnings sit under
//           the CTA. While a scan runs, the inputs and button stay
//           visible but locked (disabled); the user reads them as
//           the "what we're doing" summary. Sticks to the top of the
//           viewport when the page scrolls past it.
//
//   Right: Live area, a tall surface that fills the viewport down to
//           the layout's bottom padding. Its header doubles as the
//           live status bar (pulse + label + per-class counter chips
//           + abort button + indeterminate/determinate progress bar
//           pinned to the bottom edge). The body shows either a
//           welcoming empty state (no scan started) or the streaming
//           platform / ROM list. Auto-expands panels as ROMs arrive
//           and auto-scrolls (within its own scroll container) unless
//           the user scrolled up.
//
// Scan socket lifecycle (`scan:scanning_platform`, `scan:scanning_rom`,
// `scan:update_stats`, `scan:done`, `scan:done_ko`) is wired globally
// by `installScanLifecycle` in AppLayout; this view is pure UI.
//
// The provider selects and the hash-matcher pills are driven by
// `useScanProviders`, shared with the two scan dialogs.
import { storeToRefs } from "pinia";
import { computed, nextTick, onMounted, ref, useTemplateRef, watch } from "vue";
import { useI18n } from "vue-i18n";
import ScanHashMatcherSwitches from "@/app/components/Scan/ScanHashMatcherSwitches.vue";
import ScanInfoDialog from "@/app/components/Scan/ScanInfoDialog.vue";
import ScanLiveCounters from "@/app/components/Scan/ScanLiveCounters.vue";
import ScanPlatform from "@/app/components/Scan/ScanPlatform.vue";
import ScanProviderSelect from "@/app/components/Scan/ScanProviderSelect.vue";
import ScanTypeSelect from "@/app/components/Scan/ScanTypeSelect.vue";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import PlatformSelect from "@/app/components/shared/PlatformSelect.vue";
import { useCan } from "@/app/composables/useCan";
import { useScanProviders } from "@/app/composables/useScanProviders";
import { useScanTrigger } from "@/app/composables/useScanTrigger";
import { useScanTypeOptions } from "@/app/composables/useScanTypeOptions";
import { ROUTES } from "@/app/plugins/router";
import socket from "@/app/services/socket";
import storePlatforms from "@/app/stores/platforms";
import storeScanning from "@/app/stores/scanning";
import { scanNeedsMetadataSource, type ScanType } from "@/app/types/scan";
import { RAlert, RButton, RIcon, RProgressLinear, RTooltip } from "@/lib";

const { t } = useI18n();
const canManageLibrary = useCan("platform.edit");

// The tooltip's paragraph breaks arrive as `<br>` in every locale, and that is
// the only markup in it, so split on them rather than render the string as
// HTML.
const hashesDisabledTooltip = computed(() =>
  t("scan.hashes-disabled-tooltip")
    .split(/(?:<br\s*\/?>\s*)+/i)
    .map((paragraph) => paragraph.trim())
    .filter(Boolean),
);
const { startScan } = useScanTrigger();
const scanningStore = storeScanning();
const { scanning, scanningPlatforms, scanStats } = storeToRefs(scanningStore);
const platformsStore = storePlatforms();
const { scannablePlatforms } = storeToRefs(platformsStore);
const platformsToScan = ref<string[]>([]);

// Never-scanned folders are fetched on demand.
onMounted(() => {
  void platformsStore.fetchFilesystemPlatforms();
});
// IDs of platforms whose ScanPlatform panel is currently open.
const openPlatforms = ref<Set<number>>(new Set());

function setOpen(platformId: number, open: boolean) {
  const next = new Set(openPlatforms.value);
  if (open) next.add(platformId);
  else next.delete(platformId);
  openPlatforms.value = next;
}
const scanLog = useTemplateRef<HTMLDivElement>("scan-log");

const infoDialogOpen = ref(false);

const sortedPlatforms = computed(() =>
  [...scannablePlatforms.value].sort((a, b) =>
    a.display_name.localeCompare(b.display_name),
  ),
);

const {
  calculateHashes,
  generalProviders,
  specificProviders,
  metadataSources,
  effectiveMetadataSources,
  generalAllSelected,
  specificAllSelected,
  isLaunchboxSelected,
  launchboxRemoteEnabled,
  hashMatchers,
  setHashMatcher,
  isHashMatcherOn,
  buildScanSourceOptions,
  persistSelection,
} = useScanProviders();

// Auto-expand a platform's panel the moment it starts reporting roms. The
// panel body only lists ROMs, so firmware alone leaves nothing to show. We
// track by `id:hasRoms` so the watch fires only on the 0 → 1 transition,
// not per-ROM.
const platformsWithRomsKey = computed(() =>
  scanningPlatforms.value
    .map((p) => `${p.id}:${p.roms.length > 0 ? 1 : 0}`)
    .join(","),
);
watch(platformsWithRomsKey, () => {
  openPlatforms.value = new Set(
    scanningPlatforms.value.filter((p) => p.roms.length > 0).map((p) => p.id),
  );
});

// Auto-scroll the live log as new platforms arrive, unless the user
// scrolled down to read an earlier panel. Newest platforms are prepended,
// so we keep the view pinned to the top.
let userScrolledDown = false;
watch(
  () => scanningPlatforms.value.length,
  async () => {
    if (userScrolledDown) return;
    await nextTick();
    scanLog.value?.scrollTo({ top: 0 });
  },
);
function onScroll(e: Event) {
  const el = e.target as HTMLDivElement;
  userScrolledDown = el.scrollTop > 1;
}

const scanOptions = useScanTypeOptions();
const scanType = ref<ScanType>("quick");

const needsMetadataSource = computed(() =>
  scanNeedsMetadataSource(scanType.value),
);
const canStartScan = computed(
  () =>
    !scanning.value &&
    (!needsMetadataSource.value || effectiveMetadataSources.value.length > 0),
);

const hasResults = computed(
  () => scanning.value || scanningPlatforms.value.length > 0,
);

const liveStatusLabel = computed(() => {
  if (scanning.value) return t("scan.scanning");
  if (scanningPlatforms.value.length > 0) return t("scan.scan-complete");
  return t("scan.live-progress");
});

// Progress bar: determinate once totals are known, indeterminate
// during initial platform discovery. Clamps to 100% so the bar never
// goes past full.
const romsScanned = computed(() => scanStats.value.scanned_roms ?? 0);
const progressTotal = computed(() =>
  Math.max(scanStats.value.total_roms ?? 0, romsScanned.value),
);
const hasProgressTotal = computed(() => progressTotal.value > 0);
const progressValue = computed(() =>
  hasProgressTotal.value
    ? Math.min(100, (romsScanned.value / progressTotal.value) * 100)
    : 0,
);

function scan() {
  // Reset stats + platform list so the navbar indicator and the stats
  // bar start at 0 instead of inheriting the previous scan's final
  // counters.
  scanningStore.reset();
  scanningPlatforms.value = [];
  userScrolledDown = false;

  const started = startScan([
    {
      platform_fs_slugs: platformsToScan.value,
      type: scanType.value,
      ...buildScanSourceOptions(),
    },
  ]);
  if (!started) return;

  persistSelection();
}

function stopScan() {
  socket.emit("scan:stop");
}
</script>

<template>
  <div class="r-scan">
    <ScanInfoDialog v-model="infoDialogOpen" />

    <!-- Config card. Locked (visually dimmed via .r-scan-card--locked)
         while a scan runs so the user can read the running config without
         being tempted to edit it. The form fields stack vertically; the CTA + library management
         buttons sit in the footer below the form. -->
    <section
      class="r-scan-card"
      :class="{ 'r-scan-card--locked': scanning }"
      :aria-label="t('scan.title')"
    >
      <div class="r-scan-card__fields">
        <!-- 1. Platform controls -->
        <section class="r-scan-card__section">
          <div class="r-scan-card__section-head">
            <h3 class="r-scan-card__section-title">
              {{ t("scan.section-platforms") }}
            </h3>
            <RButton
              class="r-scan-card__info"
              icon="mdi-information-outline"
              variant="text"
              size="small"
              :aria-label="t('scan.info-dialog-title')"
              @click="infoDialogOpen = true"
            />
          </div>
          <PlatformSelect
            v-model="platformsToScan"
            :items="sortedPlatforms"
            item-key="fs_slug"
            :label="t('common.platforms')"
            prepend-inner-icon="mdi-controller"
            :icon-size="32"
            multiple
            clearable
            hide-details
            chips
            show-meta
            mark-unscanned
            :unscanned-label="t('scan.folder-not-scanned')"
            show-all-option
            promote-filled
          />
        </section>

        <!-- 2. Metadata controls: providers (2.1) + proxies (2.2)
             share one section so it reads as "data we pull from
             external sources". -->
        <section class="r-scan-card__section">
          <h3 class="r-scan-card__section-title">
            {{ t("scan.section-metadata") }}
          </h3>

          <!-- 2.1 providers: two RSelects sharing the same
               `metadataSources` model, one per category. The
               primitive's `show-all-option` is subset-safe so the
               "All" toggle in one group only affects that group's
               items. -->
          <div class="r-scan-card__subsection">
            <span class="r-scan-card__subsection-label">
              {{ t("scan.section-providers") }}
            </span>

            <ScanProviderSelect
              v-model="metadataSources"
              v-model:launchbox-remote="launchboxRemoteEnabled"
              :items="generalProviders"
              :label="t('scan.section-providers-general')"
              icon="mdi-database-search"
              :launchbox-selected="isLaunchboxSelected"
              @update:all-selected="generalAllSelected = $event"
            />
            <ScanProviderSelect
              v-if="specificProviders.length"
              v-model="metadataSources"
              :items="specificProviders"
              :label="t('scan.section-providers-specific')"
              icon="mdi-trophy-outline"
              @update:all-selected="specificAllSelected = $event"
            />
          </div>

          <!-- 2.2 proxies (hash matchers) -->
          <div class="r-scan-card__subsection">
            <span class="r-scan-card__subsection-label">
              {{ t("scan.section-proxies") }}
            </span>
            <ScanHashMatcherSwitches
              :matchers="hashMatchers"
              :is-on="isHashMatcherOn"
              @toggle="setHashMatcher"
            />
          </div>
        </section>

        <!-- 3. Scan type controls -->
        <section class="r-scan-card__section">
          <div class="r-scan-card__section-head">
            <h3 class="r-scan-card__section-title">
              {{ t("scan.section-scan-type") }}
            </h3>
            <DocsLink docs="scan-modes" :topic="t('scan.section-scan-type')" />
          </div>
          <ScanTypeSelect v-model="scanType" :items="scanOptions" />
        </section>
      </div>

      <!-- 4. Action buttons: untitled; the divider above marks the
           boundary between "config" and "actions" without a label. -->
      <footer class="r-scan-card__section r-scan-card__cta">
        <div class="r-scan-card__hints">
          <RAlert
            v-if="needsMetadataSource && effectiveMetadataSources.length === 0"
            type="warning"
            density="compact"
            :icon="false"
          >
            {{ t("scan.select-one-source") }}
          </RAlert>
          <RAlert
            v-if="!calculateHashes"
            type="warning"
            density="compact"
            :icon="false"
          >
            <span class="r-scan-card__hash-alert">
              {{ t("scan.hash-calculation-disabled") }}
              <RTooltip location="bottom">
                <template #activator="{ props: tipProps }">
                  <RIcon
                    v-bind="tipProps"
                    icon="mdi-information-outline"
                    size="14"
                    class="r-scan-card__hash-info"
                  />
                </template>
                <span class="r-scan-card__hash-info-text">
                  <span
                    v-for="(paragraph, i) in hashesDisabledTooltip"
                    :key="i"
                    >{{ paragraph }}</span
                  >
                </span>
              </RTooltip>
            </span>
          </RAlert>
        </div>

        <RButton
          class="r-scan-card__start"
          size="large"
          variant="flat"
          color="primary"
          prepend-icon="mdi-magnify-scan"
          :loading="scanning"
          :disabled="!canStartScan"
          @click="scan"
        >
          {{ scanning ? t("scan.scanning") : t("scan.scan") }}
        </RButton>

        <RButton
          v-if="canManageLibrary"
          class="r-scan-card__library"
          variant="outlined"
          prepend-icon="mdi-table-cog"
          :to="{ name: ROUTES.LIBRARY_MANAGEMENT }"
        >
          {{ t("common.library-management") }}
        </RButton>
      </footer>
    </section>

    <!-- Live progress area. When nothing has scanned yet we paint a
         calm welcoming state; once platforms start arriving we render
         a vertical stack of expansion panels with a transition group
         so each card animates in. Owns its own scroll so logs never
         push the controls off-screen. -->
    <section class="r-scan-live" aria-live="polite">
      <header class="r-scan-live__head">
        <div class="r-scan-live__status">
          <span v-if="scanning" class="r-scan-live__pulse" />
          <span class="r-scan-live__status-label">
            {{ liveStatusLabel }}
          </span>
        </div>

        <ScanLiveCounters v-if="hasResults" :stats="scanStats" />

        <div v-if="scanning" class="r-scan-live__actions">
          <RTooltip :text="t('scan.abort-scan')" location="bottom">
            <template #activator="{ props: tipProps }">
              <RButton
                v-bind="tipProps"
                icon="mdi-stop-circle-outline"
                variant="text"
                color="danger"
                size="small"
                :aria-label="t('scan.abort-scan')"
                @click="stopScan"
              />
            </template>
          </RTooltip>
        </div>

        <RProgressLinear
          v-if="scanning"
          class="r-scan-live__progress"
          :indeterminate="!hasProgressTotal"
          :model-value="progressValue"
          :height="2"
          color="primary"
          :rounded="false"
        />
      </header>

      <div ref="scan-log" class="r-scan-live__log" @scroll="onScroll">
        <div v-if="scanningPlatforms.length === 0" class="r-scan-live__empty">
          <div class="r-scan-live__empty-orb">
            <RIcon icon="mdi-radar" size="56" />
          </div>
          <p class="r-scan-live__empty-hint">
            {{
              scanning ? t("scan.empty-hint-scanning") : t("scan.empty-hint")
            }}
          </p>
        </div>

        <TransitionGroup
          v-else
          name="r-scan-panel"
          tag="div"
          class="r-scan-live__panels"
        >
          <ScanPlatform
            v-for="platform in scanningPlatforms"
            :key="platform.id"
            :platform="platform"
            :open="openPlatforms.has(platform.id)"
            class="r-scan-live__panel"
            @update:open="(v) => setOpen(platform.id, v)"
          />
        </TransitionGroup>
      </div>
    </section>
  </div>
</template>

<style scoped>
.r-scan {
  /* Master/detail: controls left, live log right. `align-items: start`
     keeps the sticky behaviour intact; the left card sticks within
     its grid cell once the page scrolls past the layout's top padding. */
  display: grid;
  grid-template-columns: minmax(360px, 1fr) minmax(0, 1.6fr);
  gap: 18px;
  align-items: stretch;
}

/* === Config card (left column) ================================
   Surface vocabulary matches the SettingsSection body used across
   Profile / Settings: solid `--r-color-bg-elevated`, plain border,
   no blur / no shadow / no gradient overlay. */
.r-scan-card {
  position: sticky;
  /* Stick just below the fixed AppNav once the page scrolls. The 14px
     gap matches the breathing room above the card in the layout. */
  top: calc(var(--r-nav-h) + 14px);
  align-self: start;
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 16px 18px 18px;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
  transition: opacity var(--r-motion-med) var(--r-motion-ease-out);
}
.r-scan-card--locked {
  /* Slight dim + pointer hold so the running scan reads as "in-flight,
     don't touch" without hiding the config. */
  opacity: 0.78;
}

.r-scan-card__fields {
  display: flex;
  flex-direction: column;
  /* Matches the parent card's 18px gap so every divider, between
     fields-internal sections AND between __fields/__cta, has the
     same breathing room above and below. */
  gap: 18px;
}

/* Each numbered section in the config card: small uppercase label
   above its content, divided from the next section by a hairline
   border-top. The first section inside `__fields` drops the border;
   the `__cta` footer
   keeps its border because it sits below `__fields` and the divider
   separates "configuration" from "actions". */
.r-scan-card__section {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 14px;
  border-top: 1px solid var(--r-color-border);
}
.r-scan-card__section:first-child {
  padding-top: 0;
  border-top: 0;
}
.r-scan-card__section-head {
  display: flex;
  align-items: center;
  gap: 4px;
}
/* The button is taller than the title, so its margin keeps the row's height. */
.r-scan-card__info {
  margin-block: -8px;
  margin-inline-start: auto;
}
.r-scan-card__section-title {
  margin: 0;
  font-size: 11px;
  font-weight: var(--r-font-weight-semibold);
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--r-color-fg-muted);
}

/* Sub-section inside Metadata (providers / proxies). Tightly spaced
   so they read as siblings of the same section, separated by a small
   muted label rather than a divider. */
.r-scan-card__subsection {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.r-scan-card__subsection-label {
  font-size: 10.5px;
  font-weight: var(--r-font-weight-medium);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--r-color-fg-faint);
}

.r-scan-card__cta {
  align-items: stretch;
  gap: 8px;
}
.r-scan-card__start {
  width: 100%;
}
.r-scan-card__library {
  width: 100%;
}
.r-scan-card__hints {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}
.r-scan-card__hints:empty {
  display: none;
}
.r-scan-card__hash-alert {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.r-scan-card__hash-info {
  cursor: help;
  color: var(--r-color-warning);
  opacity: 0.85;
  transition: opacity var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-scan-card__hash-info:hover {
  opacity: 1;
}
/* One paragraph per line, the blank line the copy used to carry as `<br><br>`. */
.r-scan-card__hash-info-text {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
}

/* === Live area (right column) ================================
   Same flat surface vocabulary as the config card (Profile-style).
   Header doubles as the live status panel (pulse + label + counters
   + abort + progress bar). The card fills from `nav-h + top gap`
   down to the SettingsLayout's bottom padding. */
.r-scan-live {
  position: sticky;
  top: calc(var(--r-nav-h) + 14px);
  align-self: start;
  display: flex;
  flex-direction: column;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
  overflow: hidden;
  /* SettingsLayout's content column adds 32px top + 60px bottom padding
     around the grid; AppLayout main reserves --r-nav-h for the fixed
     navbar. Subtracting (nav + 92) keeps the column flush with the
     available viewport so the page itself never scrolls. */
  height: calc(100vh - var(--r-nav-h) - 92px);
  min-height: 540px;
}

/* Header: three columns (status / counters / actions) with a
   progress bar pinned to the bottom edge. Layout is grid-based so
   the status label / counter chip widths can fluctuate without the
   actions slot drifting. */
.r-scan-live__head {
  position: relative;
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: center;
  column-gap: 14px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--r-color-border);
  flex-shrink: 0;
  min-height: 56px;
}

.r-scan-live__status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-brand-primary);
  white-space: nowrap;
  min-width: 132px;
}
.r-scan-live__status-label {
  letter-spacing: 0.02em;
}

/* Pulse: shown only while actively scanning. */
.r-scan-live__pulse {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--r-color-brand-primary);
  box-shadow: 0 0 0 0
    color-mix(in srgb, var(--r-color-brand-primary) 65%, transparent);
  animation: r-scan-live-pulse 1.6s ease-out infinite;
}
@keyframes r-scan-live-pulse {
  0% {
    box-shadow: 0 0 0 0
      color-mix(in srgb, var(--r-color-brand-primary) 65%, transparent);
  }
  100% {
    box-shadow: 0 0 0 12px
      color-mix(in srgb, var(--r-color-brand-primary) 0%, transparent);
  }
}
@media (prefers-reduced-motion: reduce) {
  .r-scan-live__pulse {
    animation: none;
  }
}

.r-scan-live__actions {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
}

/* Progress bar: pinned to the bottom edge of the header so it reads
   as the boundary between "what's happening" and "what's been done". */
.r-scan-live__progress {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
}

.r-scan-live__log {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  scroll-behavior: smooth;
  padding: 12px;
}

/* Empty state: calm, centred, brand-orbed icon. The orb provides the
   focal point so the panel doesn't read as a featureless rectangle. */
.r-scan-live__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 56px 24px 64px;
  color: var(--r-color-fg-muted);
  text-align: center;
  min-height: 280px;
}
.r-scan-live__empty-orb {
  display: grid;
  place-items: center;
  width: 96px;
  height: 96px;
  border-radius: 50%;
  background: radial-gradient(
    circle at 30% 30%,
    color-mix(in srgb, var(--r-color-brand-primary) 28%, transparent) 0%,
    color-mix(in srgb, var(--r-color-brand-primary) 8%, transparent) 60%,
    transparent 100%
  );
  color: var(--r-color-brand-primary);
  margin-bottom: 4px;
}
.r-scan-live__empty-title {
  margin: 0;
  font-size: 17px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
}
.r-scan-live__empty-hint {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  max-width: 600px;
}

.r-scan-live__panels {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.r-scan-live__panel {
  background: transparent;
}

/* TransitionGroup entrance: slide-in from below + fade. Cards that
   are already on screen stay put; only new arrivals animate. */
.r-scan-panel-enter-active {
  transition:
    opacity var(--r-motion-med) var(--r-motion-ease-out),
    transform var(--r-motion-med) var(--r-motion-ease-back);
}
.r-scan-panel-enter-from {
  opacity: 0;
  transform: translateY(12px);
}
.r-scan-panel-leave-active {
  transition:
    opacity var(--r-motion-fast) var(--r-motion-ease-out),
    transform var(--r-motion-fast) var(--r-motion-ease-out);
  position: absolute;
}
.r-scan-panel-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}
@media (prefers-reduced-motion: reduce) {
  .r-scan-panel-enter-active,
  .r-scan-panel-leave-active {
    transition: none;
  }
  .r-scan-panel-enter-from,
  .r-scan-panel-leave-to {
    transform: none;
  }
}

/* === Responsive ============================================== */
/* Below `md` the two columns stack: controls on top, log below. Drop
   sticky positioning so the cards flow naturally with the page. The
   log keeps an internal scroll but with a shorter min-height so it
   doesn't dominate small viewports. */
html[data-bp~="md-and-down"] .r-scan {
  grid-template-columns: 1fr;
}
html[data-bp~="md-and-down"] .r-scan-card,
html[data-bp~="md-and-down"] .r-scan-live {
  position: static;
}
html[data-bp~="md-and-down"] .r-scan-live {
  height: auto;
  min-height: 420px;
  max-height: calc(100vh - var(--r-nav-h) - 160px);
}

html[data-bp~="sm-and-down"] .r-scan-card {
  padding: 14px;
  gap: 14px;
}

/* On xs, the status label takes too much width; collapse it and let
   the counter chips claim the row. */
html[data-bp~="xs"] .r-scan-live__status {
  min-width: 0;
}
html[data-bp~="xs"] .r-scan-live__status-label {
  display: none;
}
</style>
