<script setup lang="ts">
import { useObjectUrl } from "@vueuse/core";
import type { Emitter } from "mitt";
import { computed, inject, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import CollectionCoverPicker from "@/components/Collections/CollectionCoverPicker.vue";
import HiddenGamesPicker from "@/components/Settings/HiddenGamesPicker.vue";
import VisibilitySwitch from "@/components/shared/VisibilitySwitch.vue";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RDialog, RForm, RIcon, RTextField } from "@/lib";
import collectionApi from "@/services/api/collection";
import storeCollections from "@/stores/collections";
import type { Events } from "@/types/emitter";
import { errorMessage } from "@/utils/errorMessage";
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
const name = ref("");
const description = ref("");
const isPublic = ref(false);
const selectedRomIds = ref<number[]>([]);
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
  () => valid.value && !!name.value.trim() && !submitting.value,
);

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return;
    name.value = "";
    description.value = "";
    isPublic.value = false;
    selectedRomIds.value = [...(props.initialRomIds ?? [])];
    pendingArtwork.value = null;
    pendingUrlCover.value = null;
  },
  { immediate: true },
);

function openSearchCover() {
  emitter?.emit("showSearchCoverDialog", { term: name.value.trim() });
}

function onFilePicked(file: File) {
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
          <HiddenGamesPicker
            v-model="selectedRomIds"
            :disabled="submitting"
            :placeholder="t('collection.search-games')"
          />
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

.r-create-coll__row {
  display: flex;
  align-items: center;
}
</style>
