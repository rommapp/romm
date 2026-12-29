<script setup lang="ts">
// MoreMenu: dropdown "more actions" for a ROM, anchored to the trigger
// button you pass in via the `#activator` slot. RMenu hosts the shared
// GameActionsList so the items match the right-click context menu
// exactly.
//
// Usage:
//   <MoreMenu :rom="rom">
//     <template #activator="{ props }">
//       <RButton icon="mdi-dots-horizontal" v-bind="props" />
//     </template>
//   </MoreMenu>
import { ref } from "vue";
import GameActionsList from "@/app/components/GameActions/GameActionsList.vue";
import type { SimpleRom } from "@/app/stores/roms";
import { RMenu } from "@/lib";

defineOptions({ inheritAttrs: false });

defineProps<{ rom: SimpleRom | null }>();

const open = ref(false);
</script>

<template>
  <RMenu v-model="open" :offset="8" width="260px" sheet-on-mobile>
    <template #activator="{ props: activatorProps }">
      <slot name="activator" :props="activatorProps" />
    </template>
    <GameActionsList :rom="rom" @close="open = false" />
  </RMenu>
</template>
