<script setup lang="ts">
// RawMetadataPanel (v2): textarea + action row for one provider's raw
// metadata payload. The visible "what provider is this" affordance is
// owned by whoever hosts the panel (today: the active tab in
// EditRomDialog's RTabNav, which shows the provider logo + label).
// That lets this component drop a redundant title and keep the surface
// quiet: the JSON is the content.
//
// Feature composite: knows the UpdateRom shape and the emitter event
// bus. Renders nothing if the rom has no stored data for the configured
// provider.
import type { Emitter } from "mitt";
import { computed, inject, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { UpdateRom } from "@/app/services/api/rom";
import type { Events } from "@/app/types/emitter";
import { RButton, RTextField } from "@/lib";

interface Props {
  rom: UpdateRom;
  metadataField: keyof UpdateRom;
  /** Provider display name. Used only for the textarea's aria-label
   *  so screen readers still hear "IGDB metadata JSON" even though the
   *  visible title is gone (host UI already says which provider this
   *  panel belongs to). */
  label: string;
}

const props = defineProps<Props>();

const emit = defineEmits<{
  "update:rom": [rom: UpdateRom];
}>();

const { t } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");

const isEditing = ref(false);
const metadataJson = ref("");

const hasMetadata = computed(() => Boolean(props.rom[props.metadataField]));

function initializeMetadata() {
  const metadata = props.rom[props.metadataField];
  metadataJson.value = metadata ? JSON.stringify(metadata, null, 2) : "";
  isEditing.value = false;
}

onMounted(initializeMetadata);

function startEdit() {
  isEditing.value = true;
}

function cancelEdit() {
  initializeMetadata();
}

function saveMetadata() {
  // Empty wipe: reset this provider's slot to `{}` in raw_metadata.
  if (!metadataJson.value || metadataJson.value.trim() === "") {
    emit("update:rom", {
      ...props.rom,
      raw_metadata: {
        ...props.rom.raw_metadata,
        [props.metadataField]: "{}",
      },
    });
    isEditing.value = false;
    return;
  }

  try {
    JSON.parse(metadataJson.value);
    emit("update:rom", {
      ...props.rom,
      raw_metadata: {
        ...props.rom.raw_metadata,
        [props.metadataField]: metadataJson.value,
      },
    });
    isEditing.value = false;
  } catch {
    emitter?.emit("snackbarShow", {
      msg: t("common.invalid-json"),
      icon: "mdi-close-circle",
      color: "red",
      timeout: 3000,
    });
  }
}

// aria-only: RTextField turns `label` into the input's aria-label when
// no `prefix-label` is set. No visible chrome rendered for it.
const ariaLabel = computed(() => `${props.label} ${t("rom.metadata")} JSON`);
</script>

<template>
  <div v-if="hasMetadata" class="r-raw-meta">
    <RTextField
      v-model="metadataJson"
      :label="ariaLabel"
      variant="outlined"
      :readonly="!isEditing"
      multiline
      :rows="8"
      mono
      hide-details
      spellcheck="false"
    />
    <div class="r-raw-meta__actions">
      <RButton
        v-if="!isEditing"
        variant="text"
        color="primary"
        prepend-icon="mdi-pencil-outline"
        @click="startEdit"
      >
        {{ t("common.edit") }}
      </RButton>
      <template v-else>
        <RButton variant="outlined" color="danger" @click="cancelEdit">
          {{ t("common.cancel") }}
        </RButton>
        <RButton
          variant="translucent"
          color="success"
          prepend-icon="mdi-check"
          @click="saveMetadata"
        >
          {{ t("common.save") }}
        </RButton>
      </template>
    </div>
  </div>
</template>

<style scoped>
.r-raw-meta {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.r-raw-meta__actions {
  display: flex;
  gap: 6px;
  justify-content: flex-end;
  margin-top: 2px;
}
</style>
