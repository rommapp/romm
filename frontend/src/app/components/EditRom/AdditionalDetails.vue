<script setup lang="ts">
// AdditionalDetails (v2): manual metadata overrides for the edit-ROM
// dialog.
//
// All writes go through `manual_metadata`: the backend layer where
// admins override automatic scraper output. Emitting `update:rom` with
// the merged shape keeps the parent in charge of when to actually
// commit (Save button on EditRomDialog).
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import type { UpdateRom } from "@/app/services/api/rom";
import { RELEASE_TYPES, releaseTypeLabel } from "@/app/utils/releaseTypes";
import { RComboboxField, RDateField, RSelect, RTextField } from "@/lib";

const props = defineProps<{ rom: UpdateRom }>();

const emit = defineEmits<{
  "update:rom": [rom: UpdateRom];
}>();

const { t } = useI18n();

// Age-rating items are pre-built once from the rating systems we
// surface. Stored as "SYSTEM:RATING" so a single string captures both
// halves; the combobox shows "SYSTEM - RATING" for legibility and the
// commit step translates back to the colon form the backend expects.
const AGE_RATING_SYSTEMS: { system: string; ratings: string[] }[] = [
  { system: "ESRB", ratings: ["RP", "EC", "E", "E10", "T", "M", "AO"] },
  { system: "PEGI", ratings: ["3", "7", "12", "16", "18"] },
  { system: "CERO", ratings: ["A", "B", "C", "D", "Z"] },
  { system: "USK", ratings: ["0", "6", "12", "16", "18"] },
  { system: "GRAC", ratings: ["All", "12", "15", "18", "Testing"] },
  {
    system: "CLASS_IND (Brazil)",
    ratings: ["L", "10", "12", "14", "16", "18"],
  },
  {
    system: "ACB (Australia)",
    ratings: ["G", "PG", "M", "MA15", "R18", "RC"],
  },
];

const AGE_RATING_ITEMS = AGE_RATING_SYSTEMS.flatMap(({ system, ratings }) =>
  ratings.map((r) => `${system} - ${r}`),
);

const GAME_MODE_ITEMS = computed(() => [
  t("rom.game-mode-single-player"),
  t("rom.game-mode-multiplayer"),
  t("rom.game-mode-co-operative"),
  t("rom.game-mode-split-screen"),
]);

const RELEASE_TYPE_ITEMS = computed(() =>
  RELEASE_TYPES.map((value) => ({
    title: releaseTypeLabel(value, t),
    value,
  })),
);

const manual = computed(() => props.rom.manual_metadata || {});

// Age ratings are stored as `SYSTEM:RATING` strings: convert to the
// human-readable `SYSTEM - RATING` shape the combobox uses, and back.
const ageRatingsView = computed(() =>
  (manual.value.age_ratings ?? []).map((r) => r.replace(":", " - ")),
);

function updateManualMetadata(
  field: keyof NonNullable<UpdateRom["manual_metadata"]>,
  value: string | number | string[] | null,
) {
  emit("update:rom", {
    ...props.rom,
    manual_metadata: {
      ...props.rom.manual_metadata,
      [field]: value,
    },
  });
}
</script>

<template>
  <div class="r-additional">
    <RComboboxField
      :model-value="manual.alternative_names ?? []"
      :label="t('rom.alternative-titles')"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      allow-commas
      clearable
      @update:model-value="(v) => updateManualMetadata('alternative_names', v)"
    />
    <RComboboxField
      :model-value="manual.companies ?? []"
      :label="t('rom.companies', 2)"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="(v) => updateManualMetadata('companies', v)"
    />
    <RComboboxField
      :model-value="manual.publishers ?? []"
      :label="t('rom.publishers', 2)"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="(v) => updateManualMetadata('publishers', v)"
    />
    <RComboboxField
      :model-value="manual.developers ?? []"
      :label="t('rom.developers', 2)"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="(v) => updateManualMetadata('developers', v)"
    />
    <RComboboxField
      :model-value="manual.genres ?? []"
      :label="t('rom.genres', 2)"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="(v) => updateManualMetadata('genres', v)"
    />
    <RComboboxField
      :model-value="manual.franchises ?? []"
      :label="t('rom.franchises', 2)"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="(v) => updateManualMetadata('franchises', v)"
    />
    <RDateField
      :model-value="manual.first_release_date ?? null"
      :label="t('rom.released-at')"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="
        (d) =>
          updateManualMetadata('first_release_date', d ? d.getTime() : null)
      "
    />
    <RComboboxField
      :model-value="manual.game_modes ?? []"
      :items="GAME_MODE_ITEMS"
      :label="t('rom.game-modes')"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="(v) => updateManualMetadata('game_modes', v)"
    />
    <RSelect
      :model-value="manual.release_types ?? []"
      :items="RELEASE_TYPE_ITEMS"
      :label="t('rom.release-types', 2)"
      :info="t('rom.release-types-hint')"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      multiple
      chips
      closable-chips
      clearable
      hide-details
      @update:model-value="(v) => updateManualMetadata('release_types', v)"
    />
    <RTextField
      :model-value="manual.youtube_video_id ?? ''"
      :label="t('rom.youtube-video-id')"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      hide-details
      @update:model-value="
        (v) =>
          updateManualMetadata(
            'youtube_video_id',
            v && String(v).trim() !== '' ? String(v) : null,
          )
      "
    />
    <RComboboxField
      :model-value="ageRatingsView"
      :items="AGE_RATING_ITEMS"
      :label="t('rom.age-ratings')"
      prefix-label="stacked"
      variant="outlined"
      density="comfortable"
      clearable
      @update:model-value="
        (v) =>
          updateManualMetadata(
            'age_ratings',
            v.map((r) => r.split(' - ').join(':')),
          )
      "
    />
  </div>
</template>

<style scoped>
.r-additional {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
}
</style>
