<script setup lang="ts">
// CollectionRelations: the parent and child series of a virtual collection,
// as links. Long child lists (Final Fantasy has 14) collapse behind a toggle.
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { VirtualCollectionRelationSchema } from "@/__generated__";
import { RButton, RChip } from "@/lib";
import { ROUTES } from "@/plugins/router";

const COLLAPSED_COUNT = 6;

const props = defineProps<{
  parents: VirtualCollectionRelationSchema[];
  subcollections: VirtualCollectionRelationSchema[];
}>();

const { t } = useI18n();
const expanded = ref(false);

const groups = computed(() => {
  const out: { key: string; label: string; items: typeof props.parents }[] = [];
  if (props.parents.length) {
    out.push({
      key: "parent",
      label: t("collection.relation-parent"),
      items: props.parents,
    });
  }
  for (const type of ["subseries", "spin_off_series", "story_arc"] as const) {
    const items = props.subcollections.filter((c) => c.relation_type === type);
    if (items.length) {
      out.push({
        key: type,
        label: t(`collection.relation-${type.replaceAll("_", "-")}`),
        items,
      });
    }
  }
  return out;
});

const total = computed(() =>
  groups.value.reduce((n, g) => n + g.items.length, 0),
);
const collapsible = computed(() => total.value > COLLAPSED_COUNT);

// Fill the collapsed budget group by group so every group keeps a title.
const visibleGroups = computed(() => {
  let left = expanded.value ? Infinity : COLLAPSED_COUNT;
  return groups.value
    .map((g) => {
      const items = g.items.slice(0, left);
      left -= items.length;
      return { ...g, items };
    })
    .filter((g) => g.items.length > 0);
});

const hidden = computed(
  () =>
    total.value -
    visibleGroups.value.reduce((n, g) => n + g.items.length, 0),
);
</script>

<template>
  <div v-if="groups.length" class="r-coll-rel">
    <div
      v-for="group in visibleGroups"
      :key="group.key"
      class="r-coll-rel__group"
    >
      <span class="r-coll-rel__label">{{ group.label }}</span>
      <RouterLink
        v-for="item in group.items"
        :key="item.id"
        class="r-coll-rel__link"
        :to="{
          name: ROUTES.VIRTUAL_COLLECTION,
          params: { collection: item.id },
        }"
      >
        <RChip size="small" variant="translucent" :rounded="20">
          {{ item.name }}
        </RChip>
      </RouterLink>
    </div>
    <RButton
      v-if="collapsible"
      variant="text"
      size="small"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{
        expanded
          ? t("collection.relations-show-less")
          : t("collection.relations-show-more", { n: hidden })
      }}
    </RButton>
  </div>
</template>

<style scoped>
.r-coll-rel {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  flex-basis: 100%;
}

.r-coll-rel__group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}

.r-coll-rel__label {
  font-size: var(--r-font-size-xs);
  color: var(--r-color-fg-muted);
}

.r-coll-rel__link {
  text-decoration: none;
  color: inherit;
}
</style>
