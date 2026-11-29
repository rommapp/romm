<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import HiddenGamesPicker from "@/components/Settings/HiddenGamesPicker.vue";
import VisibilitySwitch from "@/components/shared/VisibilitySwitch.vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RDialog, RForm, RTextField } from "@/lib";
import collectionApi from "@/services/api/collection";
import storeCollections from "@/stores/collections";
import { errorMessage } from "@/utils/errorMessage";
import { notBlank } from "@/utils/validation";

defineOptions({ inheritAttrs: false });

const props = defineProps<{ modelValue: boolean }>();

const emit = defineEmits<{
  (e: "update:modelValue", value: boolean): void;
}>();

const { t } = useI18n();
const snackbar = useSnackbar();
const collectionsStore = storeCollections();
const name = ref("");
const isPublic = ref(false);
const selectedRomIds = ref<number[]>([]);
const submitting = ref(false);
const valid = ref(true);
const nameRules = [notBlank()];

const canSubmit = computed(
  () => valid.value && !!name.value.trim() && !submitting.value,
);

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return;
    name.value = "";
    isPublic.value = false;
    selectedRomIds.value = [];
  },
);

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
  try {
    const collection = await collectionApi.createCollection({
      collection: { name: trimmedName, is_public: isPublic.value },
    });
    collectionsStore.addCollection(collection);

    if (selectedRomIds.value.length > 0) {
      try {
        const { data } = await collectionApi.addRomsToCollection(
          collection.id,
          selectedRomIds.value,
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
      <RForm v-model="valid" @submit="submit">
        <!-- eslint-disable vuejs-accessibility/no-autofocus -- the first field is the primary action in this modal -->
        <RTextField
          v-model="name"
          :placeholder="t('collection.name-placeholder')"
          prefix-label="stacked"
          :rules="nameRules"
          required
          autofocus
        >
          <template #prefix-label>
            {{ t("collection.name") }}
          </template>
        </RTextField>
        <HiddenGamesPicker
          v-model="selectedRomIds"
          :placeholder="t('collection.search-games')"
        />
        <!-- eslint-enable vuejs-accessibility/no-autofocus -->
        <VisibilitySwitch v-model="isPublic" :disabled="submitting" />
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
