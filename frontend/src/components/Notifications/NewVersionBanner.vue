<script setup lang="ts">
// NewVersionBanner: checks the GitHub releases API for a newer version
// than the running build (heartbeat.SYSTEM.VERSION) and surfaces a
// bottom-center sticky panel with Dismiss / "See what's new" actions.
//
// Mirrors the v1 NewVersionDialog logic so the dismissal state carries
// across UI versions (shared `ui.dismissedVersion` localStorage key):
//   * skip when VERSION isn't valid semver (e.g. "development")
//   * skip when the latest tag matches the dismissed tag
//   * skip when the release is younger than 2 hours (avoids flashing the
//     banner during a rolling release that hasn't fully published)
//
// Visual: same canvas-bg-deep + blur + lg radius vocabulary as
// UploadProgressToast. Positioned bottom-center so it never collides
// with the upload toast (bottom-right).
import { useEventListener } from "@vueuse/core";
import semver from "semver";
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useUserLocalStorage } from "@/composables/useUserLocalStorage";
import { RButton, RIcon } from "@/lib";
import storeHeartbeat from "@/stores/heartbeat";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const heartbeat = storeHeartbeat();
const { VERSION } = heartbeat.value.SYSTEM;

const latestVersion = ref(VERSION);
const dismissed = ref(VERSION === "development");
const dismissedVersion = useUserLocalStorage("ui.dismissedVersion", "");

const visible = computed(
  () =>
    semver.valid(VERSION) &&
    !dismissed.value &&
    semver.valid(latestVersion.value) &&
    semver.gt(latestVersion.value, VERSION),
);

function onDismiss() {
  dismissedVersion.value = latestVersion.value;
  dismissed.value = true;
}

function onOpenRelease() {
  window.open(
    `https://github.com/rommapp/romm/releases/tag/${latestVersion.value}`,
    "_blank",
    "noopener,noreferrer",
  );
}

async function fetchLatestVersion() {
  try {
    const response = await fetch(
      "https://api.github.com/repos/rommapp/romm/releases/latest",
    );
    const json = await response.json();
    latestVersion.value = json.tag_name;

    const publishedAt = new Date(json.published_at);
    dismissed.value =
      !semver.valid(VERSION) ||
      json.tag_name === dismissedVersion.value ||
      publishedAt.getTime() + 2 * 60 * 60 * 1000 > Date.now();
  } catch (error) {
    console.error("Failed to fetch latest version from GitHub", error);
  }
}

useEventListener(
  document,
  "network-quiesced",
  () => void fetchLatestVersion(),
  { once: true },
);
</script>

<template>
  <transition name="r-new-version">
    <div v-if="visible" class="r-new-version" role="status">
      <div class="r-new-version__head">
        <RIcon
          icon="mdi-rocket-launch-outline"
          size="18"
          class="r-new-version__icon"
        />
        <span class="r-new-version__text">
          {{ t("common.new-version-available") }}
          <span class="r-new-version__tag">{{ latestVersion }}</span>
        </span>
      </div>
      <div class="r-new-version__actions">
        <RButton
          size="small"
          variant="translucent"
          color="primary"
          prepend-icon="mdi-open-in-new"
          @click="onOpenRelease"
        >
          {{ t("common.whats-new") }}
        </RButton>
        <RButton
          size="small"
          variant="text"
          class="r-new-version__dismiss"
          @click="onDismiss"
        >
          {{ t("common.dismiss") }}
        </RButton>
      </div>
    </div>
  </transition>
</template>

<style scoped>
.r-new-version {
  position: fixed;
  /* physical: centered */
  left: 50%;
  bottom: calc(16px + var(--r-safe-b));
  transform: translateX(-50%);
  z-index: 8800;
  display: flex;
  align-items: center;
  gap: 16px;
  padding-block: 8px;
  padding-inline: 14px 8px;
  background: var(--r-color-toast-bg);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
  backdrop-filter: blur(18px);
  box-shadow:
    0 18px 36px color-mix(in srgb, black 50%, transparent),
    0 4px 10px color-mix(in srgb, black 30%, transparent);
  max-width: calc(100vw - 32px);
}

.r-new-version__head {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.r-new-version__icon {
  color: var(--r-color-brand-primary);
  flex-shrink: 0;
}

.r-new-version__text {
  font-size: 13px;
  color: var(--r-color-fg);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.r-new-version__tag {
  margin-inline-start: 6px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-brand-primary);
  font-variant-numeric: tabular-nums;
}

.r-new-version__actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
/* Extra breathing room before the dismiss link so it reads as a
   secondary, "I'm done here" affordance rather than a sibling action
   of the primary CTA. */
.r-new-version__dismiss {
  margin-inline-start: 8px;
  color: var(--r-color-fg-muted);
}

/* Slide + fade in/out from the bottom. */
.r-new-version-enter-from,
.r-new-version-leave-to {
  opacity: 0;
  transform: translate(-50%, 12px);
}
.r-new-version-enter-active,
.r-new-version-leave-active {
  transition:
    opacity var(--r-motion-med) var(--r-motion-ease-out),
    transform var(--r-motion-med) var(--r-motion-ease-out);
}

/* On narrow viewports, stack the actions under the message and let the
   panel take the full safe width. */
html[data-bp~="xs"] .r-new-version {
  inset-inline: 12px;
  bottom: calc(12px + var(--r-safe-b));
  transform: none;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  padding: 12px;
}
html[data-bp~="xs"] .r-new-version-enter-from,
html[data-bp~="xs"] .r-new-version-leave-to {
  transform: translateY(12px);
}
html[data-bp~="xs"] .r-new-version__actions {
  justify-content: flex-end;
}
</style>
