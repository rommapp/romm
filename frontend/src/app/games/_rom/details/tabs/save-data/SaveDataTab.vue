<script setup lang="ts">
// SaveDataTab: Saves + States, each its own subtab with badge counts and an
// Upload affordance. A vertical subtab list sits on the left (a picker row
// on phones), and each "Mine" section header carries Upload once it has
// items; empty sections promote the dropzone CTA instead.
//
// Each list is split into a "Mine" section (own saves/states, the public ones
// badged, each with edit, favorite and delete) and a read-only
// "Community" section (other users' public saves/states, with an author chip
// and download only). Mirrors ScreenshotsSubtab's My / Community model.
//
// URL-persistent subtab selection via `?subtab=` so deep-linking
// into a specific list works.
import { isAxiosError } from "axios";
import { storeToRefs } from "pinia";
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type {
  DetailedRomSchema,
  SaveSchema,
  StateSchema,
  UserSaveSchema,
  UserStateSchema,
} from "@/__generated__";
import { useConfirm } from "@/app/composables/useConfirm";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import AssetActions from "@/app/games/_rom/details/tabs/save-data/AssetActions.vue";
import AssetEditDialog, {
  type AssetEdit,
} from "@/app/games/_rom/details/tabs/save-data/AssetEditDialog.vue";
import AssetLabelsDialog from "@/app/games/_rom/details/tabs/save-data/AssetLabelsDialog.vue";
import AssetSelectionToolbar from "@/app/games/_rom/details/tabs/save-data/AssetSelectionToolbar.vue";
import UploadAssetDialog, {
  type UploadAssetPayload,
} from "@/app/games/_rom/details/tabs/save-data/UploadAssetDialog.vue";
import SubtabNav, {
  type SubtabNavItem,
} from "@/app/games/_rom/details/tabs/shared/SubtabNav.vue";
import { useSubtabQuery } from "@/app/games/_rom/details/tabs/shared/useSubtabQuery";
import ChannelsPanel from "@/app/islands/snapshots/components/ChannelsPanel.vue";
import { isBackup, saveDataCounts } from "@/app/islands/snapshots/utils";
import AssetList from "@/app/play/AssetList.vue";
import AssetStrip from "@/app/play/AssetStrip.vue";
import { coreOf, emulatorKey, type AssetType } from "@/app/play/assets";
import saveApi from "@/app/services/api/save";
import stateApi from "@/app/services/api/state";
import DocsLink from "@/app/shared/DocsLink.vue";
import storeAuth from "@/app/stores/auth";
import storeConfig from "@/app/stores/config";
import storeHeartbeat from "@/app/stores/heartbeat";
import { getSupportedEJSCores } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import { RButton, RDropzone } from "@/lib";
import { useBreakpoint } from "@/lib/composables/useBreakpoint";
import { useIdSelection } from "@/lib/composables/useIdSelection";

// Slot payload from AssetList/AssetStrip is the full save|state union; these
// narrow it back to the concrete schema the section's handlers expect.
type AssetSlot = SaveSchema | StateSchema | UserSaveSchema | UserStateSchema;
const asSave = (a: AssetSlot) => a as SaveSchema;
const asState = (a: AssetSlot) => a as StateSchema;

defineOptions({ inheritAttrs: false });

const props = defineProps<{ rom: DetailedRomSchema }>();
const { t } = useI18n();
const { smAndDown } = useBreakpoint();

// ---------- Subtab state (URL-persisted via `?subtab=`) ----------
const validSubtabs = ["saves", "states"] as const;
type Subtab = (typeof validSubtabs)[number];

const subTab = useSubtabQuery<Subtab>(
  "save-data",
  (value) => validSubtabs.includes(value as Subtab),
  "saves",
);

const authStore = storeAuth();
const configStore = storeConfig();
const heartbeatStore = storeHeartbeat();
const { user } = storeToRefs(authStore);
const myId = computed(() => user.value?.id ?? null);

function isOwn(asset: { user_id: number }): boolean {
  return myId.value != null && asset.user_id === myId.value;
}

// `all_user_{saves,states}` holds own (public + private) plus other users'
// public items. Split into Mine / Community the same way ScreenshotsSubtab does.
const allSaves = computed<UserSaveSchema[]>(
  () => props.rom.all_user_saves ?? [],
);
const allStates = computed<UserStateSchema[]>(
  () => props.rom.all_user_states ?? [],
);

const ownSaves = computed(() => allSaves.value.filter(isOwn));
const myBackupSaves = computed(() => ownSaves.value.filter(isBackup));
const communityBackupSaves = computed(() =>
  allSaves.value.filter((s) => !isOwn(s) && isBackup(s)),
);
const myBackupStates = computed(() =>
  allStates.value.filter(isOwn).filter(isBackup),
);
const communityBackupStates = computed(() =>
  allStates.value.filter((s) => !isOwn(s) && isBackup(s)),
);

const myChannels = computed(() =>
  (props.rom.user_channels ?? []).filter((c) => c.is_own),
);
const communityChannels = computed(() =>
  (props.rom.user_channels ?? []).filter((c) => !c.is_own),
);

/** Each subtab's badge counts everything it shows, own and community. */
const counts = computed(() =>
  saveDataCounts({
    saves: allSaves.value,
    states: allStates.value,
    channels: props.rom.user_channels ?? [],
  }),
);

// ---------- Subtab nav definitions ----------
const subtabDefs = computed<SubtabNavItem<Subtab>[]>(() => [
  {
    id: "saves",
    label: t("rom.saves-tab"),
    icon: "mdi-content-save-outline",
    badge: counts.value.saves,
  },
  {
    id: "states",
    label: t("rom.states-tab"),
    icon: "mdi-camera-outline",
    badge: counts.value.states,
  },
]);

// ---------- Upload / refresh plumbing ----------
// Every upload goes through the dialog, which asks saves for a slot and both
// for a core; dropped files land in it pre-picked.
const uploadDialog = ref<{ type: AssetType; files: File[] } | null>(null);
function openUpload(type: AssetType, files: File[] = []) {
  uploadDialog.value = { type, files };
}
function closeUpload() {
  uploadDialog.value = null;
}
// The cores the player offers plus whatever the existing files carry, keyed
// case-insensitively as the backend matches them.
const uploadCores = computed(() => {
  const cores = new Map<string, string>();
  const offered = getSupportedEJSCores(
    props.rom.platform_slug,
    heartbeatStore.value.EMULATION,
    configStore.config.EJS_NETPLAY_ENABLED,
  );
  const carried = [...ownSaves.value, ...allStates.value.filter(isOwn)].map(
    coreOf,
  );
  for (const core of [...offered, ...carried]) {
    if (!core || cores.has(emulatorKey(core))) continue;
    cores.set(emulatorKey(core), core);
  }
  return [...cores.values()];
});
async function onUploadSubmit({
  type,
  files,
  slot,
  emulator,
}: UploadAssetPayload) {
  uploadDialog.value = null;
  if (type === "save") await onSaveUpload(files, slot, emulator);
  else await onStateUpload(files, emulator);
}
const uploadingSaves = ref(false);
const uploadingStates = ref(false);

// On phones the active subtab's Upload moves from the "Mine" section header
// into the subtab picker's row.
const pickerRowUpload = computed(() => {
  const saves = subTab.value === "saves";
  if ((saves ? myBackupSaves : myBackupStates).value.length === 0) return null;
  return saves
    ? { type: "save" as const, busy: uploadingSaves.value }
    : { type: "state" as const, busy: uploadingStates.value };
});

const snackbar = useSnackbar();
const confirm = useConfirm();
const { refetchRom } = useRomSync();

async function refreshRom() {
  await refetchRom(props.rom.id);
}

async function onSaveUpload(
  files: File[],
  slot: string | null,
  emulator: string | null,
) {
  if (files.length === 0 || uploadingSaves.value) return;

  uploadingSaves.value = true;
  try {
    // A manual upload into a slot is a new version even if the bytes match.
    const results = await saveApi.uploadSaves({
      rom: props.rom,
      savesToUpload: files.map((saveFile) => ({ saveFile })),
      slot: slot ?? undefined,
      emulator: emulator ?? undefined,
      overwrite: slot !== null,
    });
    const successful = results.filter((r) => r.status === "fulfilled").length;
    const failed = results.length - successful;

    if (successful > 0) {
      snackbar.success(
        failed
          ? t("rom.saves-uploaded-with-failed", successful, {
              named: { n: successful, failed },
            })
          : t("rom.saves-uploaded-n", successful, {
              named: { n: successful },
            }),
        { icon: "mdi-check-bold" },
      );
      await refreshRom();
    } else {
      snackbar.warning(t("rom.no-saves-uploaded"), {
        icon: "mdi-close-circle",
      });
    }
  } finally {
    uploadingSaves.value = false;
  }
}

async function onStateUpload(files: File[], emulator: string | null) {
  if (files.length === 0 || uploadingStates.value) return;

  uploadingStates.value = true;
  try {
    const results = await stateApi.uploadStates({
      rom: props.rom,
      statesToUpload: files.map((stateFile) => ({ stateFile })),
      emulator: emulator ?? undefined,
    });
    const successful = results.filter((r) => r.status === "fulfilled").length;
    const failed = results.length - successful;

    if (successful > 0) {
      snackbar.success(
        failed
          ? t("rom.states-uploaded-with-failed", successful, {
              named: { n: successful, failed },
            })
          : t("rom.states-uploaded-n", successful, {
              named: { n: successful },
            }),
        { icon: "mdi-check-bold" },
      );
      await refreshRom();
    } else {
      snackbar.warning(t("rom.no-states-uploaded"), {
        icon: "mdi-close-circle",
      });
    }
  } finally {
    uploadingStates.value = false;
  }
}

// ---------- Per-row actions ----------
// Both saves and states ship `download_path` from the backend, so fire
// a synthesized anchor click rather than a window.open so the browser
// uses the right filename and skips the new-tab affordance.
function downloadAsset(asset: { download_path: string; file_name: string }) {
  const a = document.createElement("a");
  a.href = asset.download_path;
  a.download = asset.file_name;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function deleteSave(save: SaveSchema) {
  const ok = await confirm({
    title: t("rom.delete-save-title"),
    body: t("rom.delete-save-body-named", { name: save.file_name }),
    confirmText: t("rom.delete-save"),
    tone: "danger",
    requireTyped: t("rom.delete-keyword"),
  });
  if (!ok) return;
  try {
    await saveApi.deleteSaves({ saves: [save] });
    snackbar.success(t("rom.save-deleted"), { icon: "mdi-check-bold" });
    await refreshRom();
  } catch (error) {
    snackbar.error(t("rom.cant-delete-save", { error: errorMessage(error) }), {
      icon: "mdi-close-circle",
    });
  }
}

async function deleteState(state: StateSchema) {
  const ok = await confirm({
    title: t("rom.delete-state-title"),
    body: t("rom.delete-state-body-named", { name: state.file_name }),
    confirmText: t("rom.delete-state"),
    tone: "danger",
    requireTyped: t("rom.delete-keyword"),
  });
  if (!ok) return;
  try {
    await stateApi.deleteStates({ states: [state] });
    snackbar.success(t("rom.state-deleted"), { icon: "mdi-check-bold" });
    await refreshRom();
  } catch (error) {
    snackbar.error(t("rom.cant-delete-state", { error: errorMessage(error) }), {
      icon: "mdi-close-circle",
    });
  }
}

// ---------- Bulk selection (own items only) ----------
// A save and a state can share an id and both panels stay mounted, so each
// kind gets its own selection rather than one keyed by id alone.
const saveSelection = useIdSelection(() => myBackupSaves.value);
const stateSelection = useIdSelection(() => myBackupStates.value);

function selectionFor(type: AssetType) {
  return type === "save" ? saveSelection : stateSelection;
}

// A selection only makes sense against the list it was made on. Read through
// getters: `subTab` is a shallowRef, and a shallow source makes Vue fire the
// watcher on every dependency trigger, so a refresh alone would wipe it.
watch([() => subTab.value, () => props.rom.id], () => {
  saveSelection.clear();
  stateSelection.clear();
});

const allCheckedFavorite = (type: AssetType) => {
  const assets = selectionFor(type).selected.value;
  return assets.length > 0 && assets.every((a) => a.is_favorite);
};

// One bulk write at a time: each fans out a request per asset, so a second
// click would double the traffic and race the refresh.
const bulkBusy = ref(false);

/** Reports a fanned-out bulk write, then refreshes if any of it landed. */
async function reportAndRefreshBulk(
  results: PromiseSettledResult<unknown>[],
  okKey: string,
  failKey: string,
) {
  const ok = results.filter((r) => r.status === "fulfilled").length;
  if (ok > 0) {
    snackbar.success(t(okKey, ok, { named: { n: ok } }), {
      icon: "mdi-check-bold",
    });
  }
  const failed = results.find((r) => r.status === "rejected");
  if (failed) {
    snackbar.error(t(failKey, { error: errorMessage(failed.reason) }), {
      icon: "mdi-close-circle",
    });
  }
  if (ok > 0) await refreshRom();
}

async function toggleCheckedFavorite(type: AssetType) {
  const assets = selectionFor(type).selected.value;
  if (assets.length === 0 || bulkBusy.value) return;
  const isFavorite = !allCheckedFavorite(type);

  bulkBusy.value = true;
  try {
    const results = await Promise.allSettled(
      assets.map((asset) => writeFavorite(type, asset.id, isFavorite)),
    );
    await reportAndRefreshBulk(
      results,
      "rom.favorites-updated-n",
      "rom.cant-toggle-favorite",
    );
  } finally {
    bulkBusy.value = false;
  }
}

async function deleteChecked(type: AssetType) {
  const assets = selectionFor(type).selected.value;
  if (assets.length === 0 || bulkBusy.value) return;

  const ok = await confirm({
    title: t(
      type === "save" ? "rom.delete-saves-title" : "rom.delete-states-title",
      assets.length,
      { named: { n: assets.length } },
    ),
    body: t("rom.delete-assets-body"),
    confirmText: t("common.delete"),
    tone: "danger",
    requireTyped: t("rom.delete-keyword"),
  });
  if (!ok) return;

  bulkBusy.value = true;
  try {
    if (type === "save") {
      await saveApi.deleteSaves({ saves: assets as SaveSchema[] });
    } else {
      await stateApi.deleteStates({ states: assets as StateSchema[] });
    }
    // Only once the rows are gone: a failed delete keeps them checked so the
    // user can retry without picking them again.
    selectionFor(type).clear();
    snackbar.success(
      t(
        type === "save" ? "rom.saves-deleted-n" : "rom.states-deleted-n",
        assets.length,
        { named: { n: assets.length } },
      ),
      { icon: "mdi-check-bold" },
    );
    await refreshRom();
  } catch (error) {
    snackbar.error(
      t(type === "save" ? "rom.cant-delete-save" : "rom.cant-delete-state", {
        error: errorMessage(error),
      }),
      { icon: "mdi-close-circle" },
    );
    // The route deletes in a loop and raises on the first id it cannot find,
    // so a failure can still have removed the assets ahead of it.
    await refreshRom();
  } finally {
    bulkBusy.value = false;
  }
}

// ---------- Favorite (own items only) ----------
// Keyed by type too: a save and a state can share an id.
const favoritingKey = ref<string | null>(null);

function isFavoriting(type: AssetType, asset: AssetSlot): boolean {
  return favoritingKey.value === `${type}:${asset.id}`;
}

async function toggleFavorite(type: AssetType, asset: AssetSlot) {
  if (favoritingKey.value != null) return;
  favoritingKey.value = `${type}:${asset.id}`;
  const isFavorite = !asset.is_favorite;
  try {
    await writeFavorite(type, asset.id, isFavorite);
    await refreshRom();
  } catch (error) {
    snackbar.error(
      t("rom.cant-toggle-favorite", { error: errorMessage(error) }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    favoritingKey.value = null;
  }
}

function writeFavorite(type: AssetType, id: number, isFavorite: boolean) {
  return type === "save"
    ? saveApi.setSaveFavorite({ id, isFavorite })
    : stateApi.setStateFavorite({ id, isFavorite });
}

function writeLabels(type: AssetType, id: number, labels: string[]) {
  return type === "save"
    ? saveApi.setSaveLabels({ id, labels })
    : stateApi.setStateLabels({ id, labels });
}

function writeVisibility(type: AssetType, id: number, isPublic: boolean) {
  return type === "save"
    ? saveApi.setSaveVisibility({ id, isPublic })
    : stateApi.setStateVisibility({ id, isPublic });
}

function writeFileName(type: AssetType, id: number, fileName: string) {
  return type === "save"
    ? saveApi.renameSave({ id, fileName })
    : stateApi.renameState({ id, fileName });
}

// ---------- Bulk labels (own items only) ----------
// A bulk edit adds to each asset's labels, so it can never wipe one it did not
// show.
const bulkLabels = ref<{ type: AssetType } | null>(null);
const savingLabels = ref(false);

async function submitBulkLabels(labels: string[]) {
  const target = bulkLabels.value;
  if (!target || savingLabels.value) return;
  savingLabels.value = true;
  try {
    const assets = selectionFor(target.type).selected.value;
    const results = await Promise.allSettled(
      assets.map((asset) =>
        writeLabels(target.type, asset.id, [
          ...new Set([...(asset.labels ?? []), ...labels]),
        ]),
      ),
    );
    await reportAndRefreshBulk(
      results,
      "rom.labels-applied-n",
      "rom.cant-update-labels",
    );
    // Escape closes the dialog mid-save, so a slow write must not shut the
    // one the user has since opened.
    if (bulkLabels.value === target) bulkLabels.value = null;
  } finally {
    savingLabels.value = false;
  }
}

// ---------- Edit: name, labels and visibility (own items only) ----------
const editTarget = ref<{ type: AssetType; asset: AssetSlot } | null>(null);
const savingEdit = ref(false);
const takenName = ref<string | null>(null);

function openEdit(type: AssetType, asset: AssetSlot) {
  takenName.value = null;
  editTarget.value = { type, asset };
}

async function submitEdit({ fileName, labels, isPublic }: AssetEdit) {
  const target = editTarget.value;
  if (!target || savingEdit.value) return;
  const { type, asset } = target;
  savingEdit.value = true;
  try {
    // The name goes first: it is the change the server can refuse, and a
    // refusal is the field's error to show, with nothing else sent yet.
    if (fileName !== undefined) {
      try {
        await writeFileName(type, asset.id, fileName);
      } catch (error) {
        if (isAxiosError(error) && error.response?.status === 409) {
          takenName.value = fileName;
          return;
        }
        throw error;
      }
    }
    await Promise.all([
      labels && writeLabels(type, asset.id, labels),
      isPublic !== undefined && writeVisibility(type, asset.id, isPublic),
    ]);
    await refreshRom();
    if (editTarget.value === target) editTarget.value = null;
    snackbar.success(
      t(type === "save" ? "rom.save-updated" : "rom.state-updated"),
      { icon: "mdi-check-bold" },
    );
  } catch (error) {
    snackbar.error(
      t(type === "save" ? "rom.cant-update-save" : "rom.cant-update-state", {
        error: errorMessage(error),
      }),
      { icon: "mdi-close-circle" },
    );
    // The rename can land before a later write fails.
    await refreshRom();
  } finally {
    savingEdit.value = false;
  }
}

// Every label the user already put on this ROM, so an edit reuses one instead
// of coining a near-duplicate. Community items carry none: labels are private.
const labelSuggestions = computed(() =>
  [
    ...new Set(
      [...myBackupSaves.value, ...myBackupStates.value].flatMap(
        (a) => a.labels ?? [],
      ),
    ),
  ].sort((a, b) => a.localeCompare(b)),
);
</script>

<template>
  <div class="r-saves">
    <SubtabNav
      v-if="smAndDown"
      v-model="subTab"
      :items="subtabDefs"
      variant="menu"
    >
      <template #actions>
        <RButton
          v-if="pickerRowUpload"
          variant="outlined"
          size="small"
          density="comfortable"
          prepend-icon="mdi-cloud-upload-outline"
          :loading="pickerRowUpload.busy"
          :disabled="pickerRowUpload.busy"
          @click="openUpload(pickerRowUpload.type)"
        >
          {{ t("common.upload") }}
        </RButton>
      </template>
    </SubtabNav>
    <aside v-else class="r-saves__sidebar">
      <SubtabNav v-model="subTab" :items="subtabDefs" />
    </aside>

    <div class="r-saves__content">
      <!-- Saves subtab: vertical info list -->
      <section v-show="subTab === 'saves'" class="r-saves__panel">
        <!-- Mine -->
        <div class="r-saves__section">
          <header class="r-saves__section-head">
            <h3 class="r-saves__section-title">
              {{ t("rom.saves-section-mine") }}
            </h3>
            <DocsLink docs="save-data" :topic="t('rom.save-data')" />
          </header>
          <ChannelsPanel
            :rom="rom"
            :channels="myChannels"
            :saves="ownSaves"
            own
            @download="
              (path, name) =>
                downloadAsset({ download_path: path, file_name: name })
            "
          />
          <header class="r-saves__section-head">
            <div class="r-saves__section-head-text">
              <h4 class="r-saves__group-title">
                {{ t("channels.backups") }}
              </h4>
            </div>
            <RButton
              v-if="myBackupSaves.length > 0 && !smAndDown"
              variant="outlined"
              size="small"
              prepend-icon="mdi-cloud-upload-outline"
              :loading="uploadingSaves"
              :disabled="uploadingSaves"
              @click="openUpload('save')"
            >
              {{ t("common.upload") }}
            </RButton>
          </header>

          <RDropzone
            v-if="myBackupSaves.length === 0"
            :title="t('rom.saves-empty')"
            :hint="t('common.dropzone-hint')"
            :active-title="t('common.dropzone-drag-over')"
            :input-label="t('rom.upload-saves')"
            :disabled="uploadingSaves"
            multiple
            @files="openUpload('save', $event)"
          />

          <RDropzone
            v-else
            overlay
            :release-label="t('common.dropzone-drag-over')"
            :input-label="t('rom.upload-saves')"
            :disabled="uploadingSaves"
            multiple
            @files="openUpload('save', $event)"
          >
            <AssetSelectionToolbar
              :count="saveSelection.count.value"
              :total="myBackupSaves.length"
              :all-checked="saveSelection.allSelected.value"
              :some-checked="saveSelection.someSelected.value"
              :all-favorite="allCheckedFavorite('save')"
              @toggle-all="saveSelection.toggleAll()"
              @toggle-favorite="toggleCheckedFavorite('save')"
              @edit-labels="bulkLabels = { type: 'save' }"
              @delete="deleteChecked('save')"
              @clear="saveSelection.clear()"
            />
            <AssetList
              :assets="myBackupSaves"
              type="save"
              :selectable="false"
              :scrollable="false"
              checkable
              mark-public
              :checked-ids="saveSelection.selectedIds.value"
              @toggle="saveSelection.toggle($event.id)"
            >
              <template #actions="{ asset }">
                <AssetActions
                  :asset="asset"
                  type="save"
                  own
                  :favoriting="isFavoriting('save', asset)"
                  @download="downloadAsset(asset)"
                  @edit="openEdit('save', asset)"
                  @toggle-favorite="toggleFavorite('save', asset)"
                  @delete="deleteSave(asSave(asset))"
                />
              </template>
            </AssetList>
          </RDropzone>
        </div>

        <!-- Community -->
        <div
          v-if="communityBackupSaves.length > 0 || communityChannels.length > 0"
          class="r-saves__section"
        >
          <header class="r-saves__section-head">
            <div class="r-saves__section-head-text">
              <h3 class="r-saves__section-title">
                {{ t("rom.saves-section-community") }}
              </h3>
            </div>
          </header>
          <ChannelsPanel
            v-if="communityChannels.length > 0"
            :rom="rom"
            :channels="communityChannels"
            :saves="[]"
            @download="
              (path, name) =>
                downloadAsset({ download_path: path, file_name: name })
            "
          />
          <AssetList
            v-if="communityBackupSaves.length > 0"
            :assets="communityBackupSaves"
            type="save"
            :selectable="false"
            :scrollable="false"
            show-owner
          >
            <template #actions="{ asset }">
              <AssetActions
                :asset="asset"
                type="save"
                @download="downloadAsset(asset)"
              />
            </template>
          </AssetList>
        </div>
      </section>

      <!-- States subtab: tile grid (screenshot is the point) -->
      <section v-show="subTab === 'states'" class="r-saves__panel">
        <!-- Mine -->
        <div class="r-saves__section">
          <header class="r-saves__section-head">
            <div class="r-saves__section-head-text">
              <h3 class="r-saves__section-title">
                {{ t("rom.states-section-mine") }}
              </h3>
            </div>
            <DocsLink
              class="r-saves__docs"
              docs="save-data"
              :topic="t('rom.save-data')"
            />
            <RButton
              v-if="myBackupStates.length > 0 && !smAndDown"
              variant="outlined"
              size="small"
              prepend-icon="mdi-cloud-upload-outline"
              :loading="uploadingStates"
              :disabled="uploadingStates"
              @click="openUpload('state')"
            >
              {{ t("common.upload") }}
            </RButton>
          </header>

          <RDropzone
            v-if="myBackupStates.length === 0"
            :title="t('rom.states-empty')"
            :hint="t('common.dropzone-hint')"
            :active-title="t('common.dropzone-drag-over')"
            :input-label="t('rom.upload-states')"
            :disabled="uploadingStates"
            multiple
            @files="openUpload('state', $event)"
          />

          <RDropzone
            v-else
            overlay
            :release-label="t('common.dropzone-drag-over')"
            :input-label="t('rom.upload-states')"
            :disabled="uploadingStates"
            multiple
            @files="openUpload('state', $event)"
          >
            <AssetSelectionToolbar
              :count="stateSelection.count.value"
              :total="myBackupStates.length"
              :all-checked="stateSelection.allSelected.value"
              :some-checked="stateSelection.someSelected.value"
              :all-favorite="allCheckedFavorite('state')"
              @toggle-all="stateSelection.toggleAll()"
              @toggle-favorite="toggleCheckedFavorite('state')"
              @edit-labels="bulkLabels = { type: 'state' }"
              @delete="deleteChecked('state')"
              @clear="stateSelection.clear()"
            />
            <AssetStrip
              :assets="myBackupStates"
              type="state"
              :selectable="false"
              checkable
              mark-public
              :checked-ids="stateSelection.selectedIds.value"
              layout="flow"
              group-by="emulator"
              @toggle="stateSelection.toggle($event.id)"
            >
              <template #actions="{ asset }">
                <AssetActions
                  :asset="asset"
                  type="state"
                  own
                  :favoriting="isFavoriting('state', asset)"
                  @download="downloadAsset(asset)"
                  @edit="openEdit('state', asset)"
                  @toggle-favorite="toggleFavorite('state', asset)"
                  @delete="deleteState(asState(asset))"
                />
              </template>
            </AssetStrip>
          </RDropzone>
        </div>

        <!-- Community -->
        <div v-if="communityBackupStates.length > 0" class="r-saves__section">
          <header class="r-saves__section-head">
            <div class="r-saves__section-head-text">
              <h3 class="r-saves__section-title">
                {{ t("rom.states-section-community") }}
              </h3>
            </div>
          </header>
          <AssetStrip
            :assets="communityBackupStates"
            type="state"
            :selectable="false"
            layout="flow"
            group-by="emulator"
            show-owner
          >
            <template #actions="{ asset }">
              <AssetActions
                :asset="asset"
                type="state"
                @download="downloadAsset(asset)"
              />
            </template>
          </AssetStrip>
        </div>
      </section>
    </div>

    <UploadAssetDialog
      :model-value="uploadDialog !== null"
      :type="uploadDialog?.type ?? 'save'"
      :saves="myBackupSaves"
      :cores="uploadCores"
      :initial-files="uploadDialog?.files ?? []"
      @update:model-value="!$event && closeUpload()"
      @submit="onUploadSubmit"
    />

    <AssetLabelsDialog
      :model-value="bulkLabels !== null"
      :suggestions="labelSuggestions"
      :busy="savingLabels"
      @update:model-value="!$event && (bulkLabels = null)"
      @submit="submitBulkLabels"
    />

    <AssetEditDialog
      :model-value="editTarget !== null"
      :type="editTarget?.type ?? 'save'"
      :file-name="editTarget?.asset.file_name ?? ''"
      :labels="editTarget?.asset.labels ?? []"
      :is-public="!!editTarget?.asset.is_public"
      :suggestions="labelSuggestions"
      :busy="savingEdit"
      :taken-name="takenName"
      @update:model-value="!$event && (editTarget = null)"
      @submit="submitEdit"
    />
  </div>
</template>

<style scoped>
.r-saves {
  display: flex;
  align-items: stretch;
  gap: 24px;
  height: 100%;
  min-height: 0;
}

.r-saves__sidebar {
  width: 220px;
  flex-shrink: 0;
}

.r-saves__content {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.r-saves__panel {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-5);
  flex: 1;
  min-height: 0;
}

/* Mine / Community subsections within a subtab panel. Header layout
   mirrors ScreenshotsSubtab: title on the left, Upload button on the
   right when the section already has items. */
.r-saves__section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.r-saves__section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.r-saves__docs {
  margin-inline-start: auto;
}
.r-saves__section-title {
  margin: 0;
  font-size: 14px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
}
.r-saves__group-title {
  margin: 0;
  font-size: var(--r-font-size-sm);
  font-weight: var(--r-font-weight-semibold);
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--r-color-fg-muted);
}

html[data-bp~="sm-and-down"] .r-saves {
  flex-direction: column;
  gap: 14px;
}
</style>
