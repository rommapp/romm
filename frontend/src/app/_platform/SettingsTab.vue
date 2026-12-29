<script setup lang="ts">
// SettingsTab: platform-scoped settings rendered as the `Settings`
// tab inside Platform.page.vue. Details (editable name + read-only platform
// fields) with a danger zone underneath holding the destructive
// "Delete platform" action.
//
// Mutation path:
//   • `custom_name` / `description` → `platformApi.updatePlatform(...)`
//     Optimistic: the form updates the local platform reactively, a
//     snackbar fires on success/failure.
//
// Locked fields: opens the global LockFieldsDialog for every ROM on
// the platform.
//
// Delete: emitted upward (`@delete`) so the view orchestrator can
// drive the confirm + router navigation. Same vocabulary as the
// pre-tabs admin kebab.
import type { ToolbarNames } from "md-editor-v3";
import type { Emitter } from "mitt";
import { computed, inject, ref, useId, watch } from "vue";
import { useI18n } from "vue-i18n";
import DangerZone from "@/app/components/shared/DangerZone.vue";
import { AsyncMdEditor as MdEditor } from "@/app/components/shared/asyncMarkdown";
import { useCan } from "@/app/composables/useCan";
import { useSnackbar } from "@/app/composables/useSnackbar";
import { useThemeMode } from "@/app/composables/useThemeMode";
import platformApi from "@/app/services/api/platform";
import storeGalleryRoms from "@/app/stores/galleryRoms";
import storePlatforms, { type Platform } from "@/app/stores/platforms";
import type { Events } from "@/app/types/emitter";
import { formatBytes } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import { required } from "@/app/utils/validation";
import { RButton, RForm, RIcon, RTextField } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  platform: Platform;
  deleting?: boolean;
}>();

const emit = defineEmits<{
  (e: "delete"): void;
}>();

const { t } = useI18n();
const snackbar = useSnackbar();
const platformsStore = storePlatforms();
const galleryRoms = storeGalleryRoms();
const canEdit = useCan("platform.edit");
const canEditRoms = useCan("rom.edit");
const emitter = inject<Emitter<Events>>("emitter");
const hasDeleteGrant = useCan("platform.delete");
// `DELETE /platforms/{id}` gates on PLATFORMS_WRITE
const canDelete = computed(() => hasDeleteGrant.value && canEdit.value);

// ── Details edit form ──────────────────────────────────────────
const formRef = ref<InstanceType<typeof RForm> | null>(null);
const customName = ref<string>(props.platform.display_name);
const description = ref<string>(props.platform.description ?? "");
const descriptionLabelId = useId();
// The narrow settings column hides buttons that don't fit, so the toolbar has
// only the essentials.
const DESCRIPTION_TOOLBAR: ToolbarNames[] = [
  "bold",
  "italic",
  "title",
  "-",
  "unorderedList",
  "orderedList",
  "quote",
  "-",
  "link",
  "image",
  "table",
  "codeRow",
];
const saving = ref(false);

const { isLight } = useThemeMode();
const mdTheme = computed<"light" | "dark">(() =>
  isLight.value ? "light" : "dark",
);

// Re-seed on platform change (route swap, socket update) so the fields
// reflect the live canonical values. Each field is watched independently,
// and only re-seeded when it still holds the previous canonical value,
// i.e. the user has no pending local edit to it. A background update to
// one field therefore never discards an unsaved edit to the other (or to
// itself).
watch(
  () => props.platform.display_name,
  (next, prev) => {
    if (!saving.value && customName.value === (prev ?? "")) {
      customName.value = next ?? "";
    }
  },
);

watch(
  () => props.platform.description,
  (next, prev) => {
    if (!saving.value && description.value === (prev ?? "")) {
      description.value = next ?? "";
    }
  },
);

const nameRules = computed(() => [required(t("common.required", "Required"))]);
const nameDirty = computed(
  () => customName.value.trim() !== props.platform.display_name,
);
const descriptionDirty = computed(
  () => description.value.trim() !== (props.platform.description ?? ""),
);
const dirty = computed(() => nameDirty.value || descriptionDirty.value);

async function save() {
  if (!dirty.value) return;
  const result = await formRef.value?.validate();
  if (!result?.valid) return;
  saving.value = true;
  try {
    // Send each field only when it actually changed.
    const { data } = await platformApi.updatePlatform({
      platform: nameDirty.value
        ? { ...props.platform, custom_name: customName.value.trim() }
        : props.platform,
      description: descriptionDirty.value
        ? description.value.trim()
        : undefined,
    });
    platformsStore.update(data);
    if (galleryRoms.currentPlatform?.id === data.id) {
      galleryRoms.setCurrentPlatform(data);
    }
    snackbar.success(t("platform.updated", "Platform updated"), {
      icon: "mdi-check-bold",
    });
  } catch (err) {
    snackbar.error(
      t("platform.update-platform-failed", { error: errorMessage(err) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    saving.value = false;
  }
}

// md-editor indents on Tab, which would trap keyboard users in the field.
function keepTabForFocus(event: KeyboardEvent) {
  if ((event.target as HTMLElement).isContentEditable) event.stopPropagation();
}

function discard() {
  customName.value = props.platform.display_name;
  description.value = props.platform.description ?? "";
}

// ── Details (read-only) ────────────────────────────────────────
type DetailRow = { label: string; value: string };
const details = computed<DetailRow[]>(() => {
  const p = props.platform;
  const rows: DetailRow[] = [
    { label: t("common.slug"), value: p.slug },
    { label: t("settings.folder-name"), value: p.fs_slug },
  ];
  if (p.category)
    rows.push({ label: t("platform.category"), value: p.category });
  if (typeof p.generation === "number" && p.generation > 0) {
    rows.push({ label: t("platform.generation"), value: String(p.generation) });
  }
  if (p.family_name) {
    rows.push({ label: t("platform.family"), value: p.family_name });
  }
  rows.push({
    label: t("common.size-on-disk"),
    value: formatBytes(p.fs_size_bytes ?? 0, 2),
  });
  rows.push({
    label: t("common.in-library", "In library"),
    value: String(p.rom_count ?? 0),
  });
  return rows;
});
</script>

<template>
  <div class="r-settings-column">
    <section class="r-plat-settings__section">
      <header class="r-section-head">
        <RIcon icon="mdi-information-outline" size="14" />
        <span>{{ t("common.details", "Details") }}</span>
      </header>

      <!-- Only `custom_name` and `description` are user-authored; the
           rest is derived upstream and shown read-only below. -->
      <RForm ref="formRef" class="r-plat-settings__form" @submit="save">
        <RTextField
          v-model="customName"
          prefix-label="stacked"
          :placeholder="platform.name"
          :rules="nameRules"
          :disabled="!canEdit"
          hide-details="auto"
        >
          <template #prefix-label>{{ t("common.name", "Name") }}</template>
        </RTextField>
        <div role="group" :aria-labelledby="descriptionLabelId">
          <span
            :id="descriptionLabelId"
            class="r-plat-settings__description-label"
          >
            {{ t("platform.description", "Description") }}
          </span>
          <MdEditor
            v-model="description"
            no-prettier
            no-upload-img
            :theme="mdTheme"
            language="en-US"
            :preview="false"
            :toolbars="DESCRIPTION_TOOLBAR"
            :disabled="!canEdit"
            class="r-plat-settings__editor"
            @keydown.tab.capture="keepTabForFocus"
          />
        </div>
        <div v-if="dirty" class="r-plat-settings__form-actions">
          <RButton variant="text" :disabled="saving" @click="discard">
            {{ t("common.discard", "Discard") }}
          </RButton>
          <RButton
            variant="flat"
            color="primary"
            prepend-icon="mdi-check"
            :disabled="!customName.trim()"
            :loading="saving"
            @click="save"
          >
            {{ t("common.apply", "Apply") }}
          </RButton>
        </div>
      </RForm>

      <div class="r-plat-settings__details">
        <div
          v-for="row in details"
          :key="row.label"
          class="r-plat-settings__detail-row"
        >
          <span class="r-plat-settings__detail-label">{{ row.label }}</span>
          <span class="r-plat-settings__detail-value">{{ row.value }}</span>
        </div>
      </div>
    </section>

    <section v-if="canEditRoms" class="r-plat-settings__section">
      <header class="r-section-head">
        <RIcon icon="mdi-lock-outline" size="14" />
        <span>{{ t("rom.locked-fields") }}</span>
      </header>
      <p class="r-plat-settings__hint">{{ t("platform.lock-fields-hint") }}</p>
      <RButton
        variant="outlined"
        prepend-icon="mdi-lock-outline"
        @click="
          emitter?.emit('showLockFieldsDialog', { platformId: platform.id })
        "
      >
        {{ t("rom.lock-fields") }}
      </RButton>
    </section>

    <!-- Delete routes through the parent (confirm dialog + navigation
         lives in Platform.page.vue). -->
    <DangerZone
      v-if="canDelete"
      :title="t('platform.delete-platform', 'Delete platform')"
      :hint="
        t(
          'platform.delete-platform-hint',
          'Removes the platform and its ROM database entries. Files on disk are NOT deleted.',
        )
      "
    >
      <RButton
        variant="outlined"
        color="danger"
        prepend-icon="mdi-delete-outline"
        :loading="deleting"
        :disabled="deleting"
        @click="emit('delete')"
      >
        {{ t("common.delete", "Delete") }}
      </RButton>
    </DangerZone>
  </div>
</template>

<style scoped>
/* ── Name form ────────────────────────────────────────────────── */
.r-plat-settings__form {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 14px;
}
/* Matches RTextField's stacked label. */
.r-plat-settings__description-label {
  display: block;
  margin-bottom: var(--r-space-1);
  padding-inline-start: 2px;
  font-size: 12px;
  font-weight: var(--r-font-weight-medium);
  line-height: 1.2;
  color: var(--r-color-fg-muted);
}
.r-plat-settings__form .r-plat-settings__editor {
  --md-bk-color: transparent;
  --md-color: var(--r-color-fg);
  --md-border-color: var(--r-color-border);
  height: 320px;
  border-radius: var(--r-radius-md);
}
/* The toolbar menus open over the text, so they can't share its clear surface. */
.r-plat-settings__editor :deep(.md-editor-dropdown) {
  background-color: var(--r-color-panel);
}
.r-plat-settings__form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.r-plat-settings__hint {
  margin: 0 0 var(--r-space-3);
  font-size: 12px;
  color: var(--r-color-fg-muted);
}

/* ── Read-only details table ─────────────────────────────────── */
.r-plat-settings__details {
  display: flex;
  flex-direction: column;
  background: var(--r-color-bg-elevated);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  overflow: hidden;
}
.r-plat-settings__detail-row {
  display: grid;
  grid-template-columns: 140px 1fr;
  gap: 12px;
  padding: 10px 14px;
  font-size: 12px;
  border-bottom: 1px solid var(--r-color-border);
}
.r-plat-settings__detail-row:last-child {
  border-bottom: 0;
}
.r-plat-settings__detail-label {
  color: var(--r-color-fg-muted);
}
.r-plat-settings__detail-value {
  color: var(--r-color-fg);
  word-break: break-all;
}
</style>
