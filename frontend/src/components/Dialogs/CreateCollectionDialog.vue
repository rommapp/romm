<script setup lang="ts">
import { useObjectUrl } from "@vueuse/core";
import type { Emitter } from "mitt";
import { computed, inject, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import CollectionCoverPicker from "@/components/Collections/CollectionCoverPicker.vue";
import SmartCollectionCriteriaForm from "@/components/Collections/SmartCollectionCriteriaForm.vue";
import HiddenGamesPicker from "@/components/Settings/HiddenGamesPicker.vue";
import VisibilitySwitch from "@/components/shared/VisibilitySwitch.vue";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RButton,
  RDialog,
  RForm,
  RIcon,
  RSegmentedControl,
  RTextField,
} from "@/lib";
import collectionApi from "@/services/api/collection";
import storeCollections from "@/stores/collections";
import storeGalleryFilter from "@/stores/galleryFilter";
import storeGalleryRoms from "@/stores/galleryRoms";
import type { Events } from "@/types/emitter";
import { errorMessage } from "@/utils/errorMessage";
import {
  buildSmartFilterCriteria,
  hasAnySmartFilterCriteria,
  type GalleryFilterSnapshot,
  type SmartFilterCriteria,
} from "@/utils/smartCollectionCriteria";
import { notBlank } from "@/utils/validation";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  modelValue: boolean;
  initialRomIds?: number[];
}>();

const emit = defineEmits<{
  (e: "update:modelValue", value: boolean): void;
}>();

const { t } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");
const snackbar = useSnackbar();
const collectionsStore = storeCollections();
const galleryFilter = storeGalleryFilter();
const galleryRoms = storeGalleryRoms();
const name = ref("");
const description = ref("");
const isPublic = ref(false);
const selectedRomIds = ref<number[]>([]);
const collectionType = ref<"regular" | "smart">("regular");
const smartCriteriaDraft = ref<SmartFilterCriteria>({});
const pendingArtwork = ref<File | null>(null);
const pendingUrlCover = ref<string | null>(null);
const artworkUrl = useObjectUrl(pendingArtwork);
const submitting = ref(false);
const valid = ref(true);
const nameRules = [notBlank()];
const coverPreview = computed(
  () => artworkUrl.value ?? pendingUrlCover.value ?? null,
);

const canSubmit = computed(
  () =>
    valid.value &&
    !!name.value.trim() &&
    !submitting.value &&
    (collectionType.value === "regular" ||
      hasAnySmartFilterCriteria(smartCriteriaDraft.value)),
);

const smartCriteria = computed<SmartFilterCriteria>(() => {
  const snap: GalleryFilterSnapshot = {
    searchTerm: galleryFilter.searchTerm,
    filterMatched: galleryFilter.filterMatched,
    filterFavorites: galleryFilter.filterFavorites,
    filterDuplicates: galleryFilter.filterDuplicates,
    filterPlayables: galleryFilter.filterPlayables,
    filterRA: galleryFilter.filterRA,
    filterSaves: galleryFilter.filterSaves,
    filterStates: galleryFilter.filterStates,
    filterSoundtrack: galleryFilter.filterSoundtrack,
    filterMissing: galleryFilter.filterMissing,
    filterPhysical: galleryFilter.filterPhysical,
    filterVerified: galleryFilter.filterVerified,
    selectedPlatforms: galleryFilter.selectedPlatforms,
    platformsLogic: galleryFilter.platformsLogic,
    selectedGenres: galleryFilter.selectedGenres,
    genresLogic: galleryFilter.genresLogic,
    selectedFranchises: galleryFilter.selectedFranchises,
    franchisesLogic: galleryFilter.franchisesLogic,
    selectedCollections: galleryFilter.selectedCollections,
    collectionsLogic: galleryFilter.collectionsLogic,
    selectedCompanies: galleryFilter.selectedCompanies,
    companiesLogic: galleryFilter.companiesLogic,
    selectedPublishers: galleryFilter.selectedPublishers,
    publishersLogic: galleryFilter.publishersLogic,
    selectedDevelopers: galleryFilter.selectedDevelopers,
    developersLogic: galleryFilter.developersLogic,
    selectedAgeRatings: galleryFilter.selectedAgeRatings,
    ageRatingsLogic: galleryFilter.ageRatingsLogic,
    selectedRegions: galleryFilter.selectedRegions,
    regionsLogic: galleryFilter.regionsLogic,
    selectedLanguages: galleryFilter.selectedLanguages,
    languagesLogic: galleryFilter.languagesLogic,
    selectedPlayerCounts: galleryFilter.selectedPlayerCounts,
    playerCountsLogic: galleryFilter.playerCountsLogic,
    selectedMetadataProviders: galleryFilter.selectedMetadataProviders,
    metadataProvidersLogic: galleryFilter.metadataProvidersLogic,
    selectedLengthMinHours: galleryFilter.selectedLengthMinHours,
    selectedLengthMaxHours: galleryFilter.selectedLengthMaxHours,
    selectedTags: galleryFilter.selectedTags,
    tagsLogic: galleryFilter.tagsLogic,
    selectedStatuses: galleryFilter.selectedStatuses,
    statusesLogic: galleryFilter.statusesLogic,
  };
  return buildSmartFilterCriteria(snap, {
    currentPlatform: galleryRoms.currentPlatform,
    currentCollectionId: galleryRoms.currentCollection?.id ?? null,
    currentVirtualCollectionId:
      galleryRoms.currentVirtualCollection?.id ?? null,
    currentSmartCollectionId: galleryRoms.currentSmartCollection?.id ?? null,
  });
});

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return;
    name.value = "";
    description.value = "";
    isPublic.value = false;
    collectionType.value = "regular";
    smartCriteriaDraft.value = smartCriteria.value;
    selectedRomIds.value = [...(props.initialRomIds ?? [])];
    pendingArtwork.value = null;
    pendingUrlCover.value = null;
  },
  { immediate: true },
);

function openSearchCover() {
  emitter?.emit("showSearchCoverDialog", { term: name.value.trim() });
}

const supportedCoverTypes = new Set([
  "image/png",
  "image/jpeg",
  "image/webp",
  "image/gif",
  "image/jxl",
]);

function onFilePicked(file: File) {
  const extension = file.name.toLowerCase().split(".").pop();
  const supported =
    supportedCoverTypes.has(file.type) ||
    (file.type === "" && extension === "jxl");
  if (!supported) {
    snackbar.error(
      t("rom.upload-file-rejected", {
        name: file.name,
        error: file.type || file.name,
      }),
      { icon: "mdi-close-circle" },
    );
    return;
  }
  pendingArtwork.value = file;
  pendingUrlCover.value = null;
}

function onUrlCover(url: string) {
  if (!props.modelValue) return;
  pendingUrlCover.value = url;
  pendingArtwork.value = null;
}

function clearArtwork() {
  pendingArtwork.value = null;
  pendingUrlCover.value = null;
}

useEmitterEvent("updateUrlCover", onUrlCover);

function close() {
  if (!submitting.value) emit("update:modelValue", false);
}

async function submit() {
  const trimmedName = name.value.trim();
  if (!canSubmit.value) return;
  if (
    collectionsStore.ownedCollections.some(
      (collection) => collection.name === trimmedName,
    )
  ) {
    snackbar.error(t("collection.name-exists"), { icon: "mdi-close-circle" });
    return;
  }

  submitting.value = true;
  const selectedIds = [...selectedRomIds.value];
  try {
    if (collectionType.value === "smart") {
      const collection = await collectionApi.createSmartCollection({
        smartCollection: {
          name: trimmedName,
          description: description.value,
          filter_criteria: smartCriteriaDraft.value,
          is_public: isPublic.value,
        },
      });
      collectionsStore.addSmartCollection(collection);
    } else {
      const collection = await collectionApi.createCollection({
        collection: {
          name: trimmedName,
          description: description.value,
          is_public: isPublic.value,
          artwork: pendingArtwork.value ?? undefined,
          url_cover: pendingUrlCover.value,
        },
      });
      collectionsStore.addCollection(collection);

      if (selectedIds.length > 0) {
        try {
          const { data } = await collectionApi.addRomsToCollection(
            collection.id,
            selectedIds,
          );
          collectionsStore.updateCollection(data);
        } catch (error: unknown) {
          snackbar.error(errorMessage(error, t("rom.collection-add-failed")), {
            icon: "mdi-close-circle",
          });
        }
      }
    }

    emit("update:modelValue", false);
  } catch (error: unknown) {
    snackbar.error(errorMessage(error, t("collection.create-failed")), {
      icon: "mdi-close-circle",
    });
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <RDialog
    :model-value="modelValue"
    icon="mdi-bookmark-plus-outline"
    :width="560"
    scroll-content
    cancelable
    :cancel-disabled="submitting"
    @update:model-value="(value) => !value && close()"
    @close="close"
  >
    <template #header>
      <span>{{ t("collection.create-collection") }}</span>
    </template>

    <template #content>
      <RForm v-model="valid" disable-enter-submit @submit="submit">
        <!-- eslint-disable vuejs-accessibility/no-autofocus -- the first field is the primary action in this modal -->
        <div class="r-settings-column">
          <CollectionCoverPicker
            :cover-src="coverPreview"
            :alt="name"
            :disabled="submitting"
            @search="openSearchCover"
            @upload="onFilePicked"
            @remove="clearArtwork"
          />
          <div class="r-create-coll__type">
            <span class="r-create-coll__type-label">{{
              t("common.type")
            }}</span>
            <RSegmentedControl
              v-model="collectionType"
              :items="[
                {
                  id: 'regular',
                  icon: 'mdi-bookmark-outline',
                  label: t('collection.kind-standard'),
                  title: t('collection.kind-standard'),
                  ariaLabel: t('collection.kind-standard'),
                },
                {
                  id: 'smart',
                  icon: 'mdi-flash',
                  label: t('collection.kind-smart'),
                  title: t('collection.kind-smart'),
                  ariaLabel: t('collection.kind-smart'),
                },
              ]"
              variant="tab"
              :aria-label="t('common.type')"
            />
          </div>
          <section class="r-create-coll__section">
            <header class="r-section-head">
              <RIcon icon="mdi-information-outline" size="14" />
              <span>{{ t("common.details") }}</span>
            </header>
            <div class="r-create-coll__form">
              <RTextField
                v-model="name"
                :placeholder="t('collection.name')"
                prefix-label="stacked"
                :rules="nameRules"
                :disabled="submitting"
                required
                autofocus
              >
                <template #prefix-label>
                  {{ t("collection.name") }}
                </template>
              </RTextField>
              <RTextField
                v-model="description"
                :placeholder="t('collection.description')"
                prefix-label="stacked"
                multiline
                :rows="3"
                :disabled="submitting"
                hide-details
              >
                <template #prefix-label>
                  {{ t("collection.description") }}
                </template>
              </RTextField>
              <div class="r-create-coll__row">
                <VisibilitySwitch v-model="isPublic" :disabled="submitting" />
              </div>
            </div>
          </section>
          <div class="r-create-coll__collection-options">
            <HiddenGamesPicker
              v-if="collectionType === 'regular'"
              v-model="selectedRomIds"
              :disabled="submitting"
              :placeholder="t('collection.search-games')"
            />
            <section v-else class="r-create-coll__smart">
              <header class="r-section-head">
                <RIcon icon="mdi-filter-variant" size="14" />
                <span>{{ t("collection.filters") }}</span>
              </header>
              <SmartCollectionCriteriaForm
                v-model="smartCriteriaDraft"
                :disabled="submitting"
              />
            </section>
          </div>
        </div>
        <!-- eslint-enable vuejs-accessibility/no-autofocus -->
      </RForm>
    </template>

    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-check"
        :disabled="!canSubmit"
        :loading="submitting"
        @click="submit"
      >
        {{ t("common.create") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-create-coll__form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.r-create-coll__type {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.r-create-coll__type-label {
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-xs);
  font-weight: var(--r-font-weight-semibold);
  text-transform: uppercase;
  letter-spacing: 0.08em;
}

.r-create-coll__row {
  display: flex;
  align-items: center;
}
</style>
