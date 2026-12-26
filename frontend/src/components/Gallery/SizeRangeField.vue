<script setup lang="ts">
// SizeRangeField: a file size range typed in KB, MB or GB, held in bytes.
import { ref } from "vue";
import { useI18n } from "vue-i18n";
import { RSegmentedControl } from "@/lib";
import {
  SIZE_UNITS,
  fromBytes,
  toBytes,
  unitForBytes,
  type SizeUnit,
} from "@/utils/fileSizes";
import NumberField from "./NumberField.vue";

defineOptions({ inheritAttrs: false });

// In the largest unit this is still a safe integer of bytes.
const MAX_AMOUNT = 1_000_000;

const min = defineModel<number | null>("min", { required: true });
const max = defineModel<number | null>("max", { required: true });

const { t } = useI18n();

const unit = ref<SizeUnit>(unitForBytes(max.value ?? min.value));
const unitItems = SIZE_UNITS.map((id) => ({ id, label: id }));

function inUnit(bytes: number | null): number | null {
  return bytes === null ? null : fromBytes(bytes, unit.value);
}

function inBytes(amount: number | null): number | null {
  return amount === null ? null : toBytes(amount, unit.value);
}

// The typed numbers stay as they are and take on the new unit.
function setUnit(next: SizeUnit) {
  const amounts = [inUnit(min.value), inUnit(max.value)] as const;
  unit.value = next;
  min.value = inBytes(amounts[0]);
  max.value = inBytes(amounts[1]);
}
</script>

<template>
  <div v-bind="$attrs" class="size-range">
    <NumberField
      :model-value="inUnit(min)"
      :label="t('platform.range-min')"
      icon="mdi-harddisk"
      :max="MAX_AMOUNT"
      :placeholder="t('platform.size-any')"
      @update:model-value="min = inBytes($event)"
    />
    <NumberField
      :model-value="inUnit(max)"
      :label="t('platform.range-max')"
      icon="mdi-harddisk"
      :max="MAX_AMOUNT"
      :placeholder="t('platform.size-any')"
      @update:model-value="max = inBytes($event)"
    />
    <RSegmentedControl
      class="size-range__unit"
      :model-value="unit"
      :items="unitItems"
      size="small"
      :aria-label="t('platform.size-unit')"
      @update:model-value="setUnit"
    />
  </div>
</template>

<style scoped>
.size-range {
  display: grid;
  /* `minmax(0, …)`: an input's intrinsic width would floor a bare `1fr`. */
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.size-range__unit {
  grid-column: 1 / -1;
  justify-self: start;
}
</style>
