<script setup lang="ts">
// MemoryCardManager: manages the caller's own whole memory cards for one
// emulator. Edit (name and visibility), delete, and browse per-card version
// history. Shared surface, mounted two ways:
//   1. In an RDialog opened from MemoryCardPicker's gear (in the play flow).
//   2. As the gated "Memory cards" tab on the platform page.
//
// Cards key HARD on `emulator`; `platformId` is only a creation/display hint.
// All routes here are `me`-scoped (own cards), so no permission gating beyond
// being signed in. Deleting a card also removes its version archives from the
// filesystem, so delete is a typed-confirm destructive action.
import { computed, reactive, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type {
  MemoryCardSchema,
  MemoryCardVersionSchema,
} from "@/__generated__";
import MemoryCardDialog, {
  type MemoryCardFields,
} from "@/app/components/Player/MemoryCardDialog.vue";
import memoryCardApi from "@/app/components/Player/api/memory-card";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import PublicBadge from "@/app/components/shared/PublicBadge.vue";
import { useConfirm } from "@/app/composables/useConfirm";
import { useFetchState } from "@/app/composables/useFetchState";
import { useSnackbar } from "@/app/composables/useSnackbar";
import { formatBytes, formatRelativeDate } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import { RButton, RChip, REmptyState, RIcon, RSpinner, RTooltip } from "@/lib";

const props = defineProps<{
  emulator: string;
  platformId?: number | null;
}>();

const emit = defineEmits<{
  // Fired after any mutation so a host (e.g. the picker) can refresh.
  (e: "changed"): void;
}>();

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();

const {
  state: cards,
  isLoading: loading,
  execute: fetchCards,
} = useFetchState(
  (emulator: string) =>
    memoryCardApi.getMemoryCards({ emulator }).then(({ data }) => data),
  [],
  {
    immediate: false,
    onError: (err) => {
      console.error("[memory-cards] Could not fetch cards:", err);
      cards.value = [];
    },
  },
);

async function load(emulator: string): Promise<void> {
  if (!emulator) return;
  await fetchCards(emulator);
}

watch(() => props.emulator, load, { immediate: true });

// ── Create ──────────────────────────────────────────────────────────
const showCreate = ref(false);
const creating = ref(false);

async function submitCreate({
  name,
  isPublic,
}: MemoryCardFields): Promise<void> {
  if (creating.value) return;
  creating.value = true;
  try {
    const { data } = await memoryCardApi.createMemoryCard({
      name,
      emulator: props.emulator,
      platform_id: props.platformId ?? null,
      is_public: isPublic,
    });
    cards.value = [data, ...cards.value];
    showCreate.value = false;
    emit("changed");
    snackbar.success(t("play.memory-card-created"), { icon: "mdi-check-bold" });
  } catch (err) {
    snackbar.error(
      `${t("play.memory-card-create-failed")}: ${errorMessage(err)}`,
      {
        icon: "mdi-close-circle",
      },
    );
  } finally {
    creating.value = false;
  }
}

// ── Edit ────────────────────────────────────────────────────────────
const editTarget = ref<MemoryCardSchema | null>(null);
const savingEdit = ref(false);

async function submitEdit({ name, isPublic }: MemoryCardFields): Promise<void> {
  const card = editTarget.value;
  if (!card || savingEdit.value) return;
  savingEdit.value = true;
  try {
    let updated = card;
    if (name !== card.name) {
      ({ data: updated } = await memoryCardApi.renameMemoryCard({
        id: card.id,
        name,
      }));
    }
    if (isPublic !== (card.is_public ?? false)) {
      ({ data: updated } = await memoryCardApi.setMemoryCardVisibility({
        id: card.id,
        isPublic,
      }));
    }
    cards.value = cards.value.map((c) => (c.id === updated.id ? updated : c));
    if (editTarget.value === card) editTarget.value = null;
    emit("changed");
    snackbar.success(t("play.memory-card-edited"), { icon: "mdi-check-bold" });
  } catch (err) {
    snackbar.error(
      `${t("play.memory-card-edit-failed")}: ${errorMessage(err)}`,
      {
        icon: "mdi-close-circle",
      },
    );
    // The rename can land before the visibility write fails.
    void load(props.emulator);
  } finally {
    savingEdit.value = false;
  }
}

// ── Delete ──────────────────────────────────────────────────────────
const deleting = reactive(new Set<number>());

async function confirmDelete(card: MemoryCardSchema): Promise<void> {
  // The confirmation is awaited, so without this a second press stacks a
  // second dialog behind the first and deletes a card that is already gone.
  if (deleting.has(card.id)) return;
  deleting.add(card.id);
  const ok = await confirm({
    title: t("play.delete-memory-card"),
    body: t("play.delete-memory-card-body", { name: card.name }),
    confirmText: t("common.delete"),
    tone: "danger",
    requireTyped: card.name,
  });
  try {
    if (!ok) return;
    await memoryCardApi.deleteMemoryCards({ cards: [card] });
    cards.value = cards.value.filter((c) => c.id !== card.id);
    versions.delete(card.id);
    emit("changed");
    snackbar.success(t("play.memory-card-deleted"), {
      icon: "mdi-check-circle",
    });
  } catch (err) {
    snackbar.error(
      `${t("play.memory-card-delete-failed")}: ${errorMessage(err)}`,
      {
        icon: "mdi-close-circle",
      },
    );
  } finally {
    deleting.delete(card.id);
  }
}

// ── Version history (lazy per card) ─────────────────────────────────
type VersionState = "loading" | MemoryCardVersionSchema[];
const versions = reactive(new Map<number, VersionState>());
const expanded = reactive(new Set<number>());

function isExpanded(id: number): boolean {
  return expanded.has(id);
}

async function loadVersions(cardId: number): Promise<void> {
  versions.set(cardId, "loading");
  try {
    const { data } = await memoryCardApi.getMemoryCardVersions({ id: cardId });
    versions.set(cardId, data);
  } catch (err) {
    console.warn("[memory-cards] Could not fetch versions:", err);
    versions.set(cardId, []);
  }
}

async function toggleVersions(card: MemoryCardSchema): Promise<void> {
  if (expanded.has(card.id)) {
    expanded.delete(card.id);
    return;
  }
  expanded.add(card.id);
  if (versions.has(card.id)) return;
  await loadVersions(card.id);
}

function versionList(id: number): MemoryCardVersionSchema[] {
  const v = versions.get(id);
  return Array.isArray(v) ? v : [];
}
function versionsLoading(id: number): boolean {
  return versions.get(id) === "loading";
}

// ── Download / upload ───────────────────────────────────────────────
const downloading = reactive(new Set<number>());
const uploading = ref(false);
const uploadInput = ref<HTMLInputElement | null>(null);

function filenameFromResponse(disposition: unknown, fallback: string): string {
  const match = /filename="?([^";]+)"?/.exec(
    typeof disposition === "string" ? disposition : "",
  );
  return match?.[1] ?? fallback;
}

async function downloadCard(card: MemoryCardSchema): Promise<void> {
  if (downloading.has(card.id)) return;
  downloading.add(card.id);
  try {
    const response = await memoryCardApi.downloadMemoryCard({ id: card.id });
    const url = URL.createObjectURL(response.data);
    const a = document.createElement("a");
    a.href = url;
    a.download = filenameFromResponse(
      response.headers["content-disposition"],
      `${card.name}.zip`,
    );
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  } catch (err) {
    // The body of a failed blob request is itself a blob, so the usual detail
    // extraction has nothing to read: go by status instead.
    const status = (err as { response?: { status?: number } })?.response
      ?.status;
    snackbar.error(
      status === 404
        ? t("play.memory-card-no-data")
        : t("play.memory-card-download-failed"),
      { icon: "mdi-close-circle" },
    );
  } finally {
    downloading.delete(card.id);
  }
}

function pickUpload(): void {
  const input = uploadInput.value;
  if (!input) return;
  // Clear first, so picking the same file twice still fires change.
  input.value = "";
  input.click();
}

async function onUploadPicked(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file || uploading.value) return;
  uploading.value = true;
  let created: MemoryCardSchema | null = null;
  try {
    const { data } = await memoryCardApi.createMemoryCard({
      name: file.name.replace(/\.zip$/i, "").trim() || t("play.memory-card"),
      emulator: props.emulator,
      platform_id: props.platformId ?? null,
    });
    created = data;
    await memoryCardApi.uploadMemoryCardVersion({ id: data.id, file });
    await load(props.emulator);
    emit("changed");
    snackbar.success(t("play.memory-card-uploaded"), {
      icon: "mdi-check-bold",
    });
  } catch (err) {
    // A card whose upload failed holds nothing, so drop it rather than leave
    // an empty card behind.
    if (created) {
      await memoryCardApi
        .deleteMemoryCards({ cards: [created] })
        .catch((cleanupErr) => {
          // The empty card survives; say so rather than reporting only the
          // upload failure and leaving it unexplained in the list.
          console.warn(
            "[memory-cards] Could not remove empty card:",
            cleanupErr,
          );
          void load(props.emulator);
        });
    }
    snackbar.error(
      `${t("play.memory-card-upload-failed")}: ${errorMessage(err)}`,
      {
        icon: "mdi-close-circle",
      },
    );
  } finally {
    uploading.value = false;
  }
}

const hasCards = computed(() => cards.value.length > 0);
</script>

<template>
  <div class="r-mc-mgr">
    <header v-if="hasCards" class="r-mc-mgr__head">
      <span class="r-mc-mgr__count">
        {{ t("play.memory-card-count", { count: cards.length }) }}
      </span>
      <DocsLink docs="memory-cards" :topic="t('play.memory-cards')" />
      <RButton
        variant="text"
        size="small"
        prepend-icon="mdi-upload"
        :disabled="uploading"
        @click="pickUpload"
      >
        {{ t("play.upload-memory-card") }}
      </RButton>
      <RButton
        variant="text"
        size="small"
        prepend-icon="mdi-plus"
        @click="showCreate = true"
      >
        {{ t("play.new-memory-card") }}
      </RButton>
    </header>

    <ul v-if="hasCards" class="r-mc-mgr__list">
      <li v-for="card in cards" :key="card.id" class="r-mc-mgr__item">
        <div class="r-mc-mgr__row">
          <RIcon icon="mdi-sd" size="16" class="r-mc-mgr__row-icon" />
          <div class="r-mc-mgr__row-body">
            <div class="r-mc-mgr__row-name-line">
              <span class="r-mc-mgr__row-name">{{ card.name }}</span>
              <PublicBadge v-if="card.is_public" inline />
            </div>
            <span class="r-mc-mgr__row-meta">
              {{
                t("play.memory-card-updated", {
                  when: formatRelativeDate(card.updated_at),
                })
              }}
            </span>
          </div>
          <div class="r-mc-mgr__row-actions">
            <RButton
              variant="text"
              size="small"
              icon="mdi-download"
              :disabled="downloading.has(card.id)"
              :aria-label="t('play.download-memory-card')"
              :tooltip="t('play.download-memory-card')"
              @click="downloadCard(card)"
            />
            <RButton
              variant="text"
              size="small"
              icon="mdi-pencil-outline"
              :aria-label="t('play.edit-memory-card')"
              :tooltip="t('play.edit-memory-card')"
              @click="editTarget = card"
            />
            <RButton
              :variant="isExpanded(card.id) ? 'translucent' : 'text'"
              :color="isExpanded(card.id) ? 'primary' : undefined"
              size="small"
              icon="mdi-history"
              :aria-label="t('play.memory-card-versions')"
              :aria-expanded="isExpanded(card.id)"
              :tooltip="t('play.memory-card-versions')"
              @click="toggleVersions(card)"
            />
            <RButton
              variant="text"
              size="small"
              icon="mdi-delete-outline"
              color="danger"
              :disabled="deleting.has(card.id)"
              :aria-label="t('play.delete-memory-card')"
              :tooltip="t('play.delete-memory-card')"
              @click="confirmDelete(card)"
            />
          </div>
        </div>

        <!-- Version history (lazy) -->
        <div v-if="isExpanded(card.id)" class="r-mc-mgr__versions">
          <div v-if="versionsLoading(card.id)" class="r-mc-mgr__versions-empty">
            <RSpinner :size="14" />
            <span>{{ t("play.memory-card-versions") }}</span>
          </div>
          <p
            v-else-if="versionList(card.id).length === 0"
            class="r-mc-mgr__versions-empty"
          >
            {{ t("play.memory-card-no-versions") }}
          </p>
          <ul v-else class="r-mc-mgr__versions-list">
            <li
              v-for="v in versionList(card.id)"
              :key="v.id"
              class="r-mc-mgr__version"
              :class="{ 'r-mc-mgr__version--missing': v.missing_from_fs }"
            >
              <RIcon icon="mdi-content-save-outline" size="13" />
              <span class="r-mc-mgr__version-when">
                {{ formatRelativeDate(v.created_at) }}
              </span>
              <RChip size="x-small" variant="translucent">
                {{ formatBytes(v.file_size_bytes) }}
              </RChip>
              <span class="r-mc-mgr__version-spacer" />
              <a
                v-if="!v.missing_from_fs"
                :href="v.download_path"
                :download="v.file_name"
                class="r-mc-mgr__version-dl"
                :aria-label="t('common.download')"
              >
                <RIcon icon="mdi-download" size="14" />
                <RTooltip
                  activator="parent"
                  :text="t('common.download')"
                  location="top"
                />
              </a>
            </li>
          </ul>
        </div>
      </li>
    </ul>

    <REmptyState
      v-else-if="!loading"
      variant="boxed"
      icon="mdi-sd"
      :title="t('play.memory-cards-empty')"
    >
      <template #actions>
        <RButton
          variant="flat"
          color="primary"
          prepend-icon="mdi-plus"
          @click="showCreate = true"
        >
          {{ t("play.new-memory-card") }}
        </RButton>
        <RButton
          variant="text"
          prepend-icon="mdi-upload"
          :disabled="uploading"
          @click="pickUpload"
        >
          {{ t("play.upload-memory-card") }}
        </RButton>
      </template>
      <template #corner>
        <DocsLink docs="memory-cards" :topic="t('play.memory-cards')" />
      </template>
    </REmptyState>

    <input
      ref="uploadInput"
      type="file"
      accept=".zip,application/zip"
      class="r-mc-mgr__file"
      :aria-label="t('play.upload-memory-card')"
      @change="onUploadPicked"
    />

    <MemoryCardDialog
      v-model="showCreate"
      :title="t('play.create-memory-card')"
      :confirm-label="t('common.create')"
      confirm-icon="mdi-plus"
      :busy="creating"
      @submit="submitCreate"
    />

    <MemoryCardDialog
      :model-value="editTarget !== null"
      icon="mdi-pencil-outline"
      :title="t('play.edit-memory-card')"
      :confirm-label="t('common.save')"
      :initial-name="editTarget?.name ?? ''"
      :initial-public="editTarget?.is_public ?? false"
      :busy="savingEdit"
      @update:model-value="
        (v) => {
          if (!v) editTarget = null;
        }
      "
      @submit="submitEdit"
    />
  </div>
</template>

<style scoped>
.r-mc-mgr {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.r-mc-mgr__head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.r-mc-mgr__count {
  margin-right: auto;
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg-secondary);
}

.r-mc-mgr__list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  overflow: hidden;
  background: var(--r-color-bg-elevated);
}

.r-mc-mgr__item {
  border-bottom: 1px solid var(--r-color-border);
}
.r-mc-mgr__item:last-child {
  border-bottom: 0;
}

.r-mc-mgr__row {
  display: grid;
  grid-template-columns: auto 1fr auto;
  gap: 10px;
  align-items: center;
  padding: 10px 12px;
  transition: background var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-mc-mgr__row:hover {
  background: var(--r-color-surface-hover);
}

.r-mc-mgr__row-icon {
  color: var(--r-color-fg-muted);
}

.r-mc-mgr__row-body {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.r-mc-mgr__row-name-line {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.r-mc-mgr__row-name {
  font-size: 13px;
  font-weight: var(--r-font-weight-medium);
  color: var(--r-color-fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.r-mc-mgr__row-meta {
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-muted);
}

.r-mc-mgr__row-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.r-mc-mgr__file {
  display: none;
}

/* ── Versions ──────────────────────────────────────────────────── */
.r-mc-mgr__versions {
  padding: 4px 12px 10px 38px;
  background: var(--r-color-bg);
}
.r-mc-mgr__versions-empty {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  padding: 6px 0;
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-muted);
}
.r-mc-mgr__versions-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.r-mc-mgr__version {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-secondary);
}
.r-mc-mgr__version--missing {
  color: var(--r-color-fg-muted);
  text-decoration: line-through;
}
.r-mc-mgr__version-when {
  font-weight: var(--r-font-weight-medium);
}
.r-mc-mgr__version-spacer {
  flex: 1 1 auto;
}
.r-mc-mgr__version-dl {
  display: inline-flex;
  align-items: center;
  color: var(--r-color-fg-secondary);
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-mc-mgr__version-dl:hover {
  color: var(--r-color-brand-primary);
}
</style>
