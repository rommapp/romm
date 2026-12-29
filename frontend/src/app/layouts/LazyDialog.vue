<script setup lang="ts">
// Downloads a dialog the first time one of its events fires, then sends it
// that event again once it can listen for itself.
import type { Emitter } from "mitt";
import {
  type Component,
  inject,
  nextTick,
  onScopeDispose,
  shallowRef,
} from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import { useEmitterEvent } from "@/app/composables/useEmitterEvent";
import { useIsAlive } from "@/app/composables/useIsAlive";
import { useSnackbar } from "@/app/composables/useSnackbar";
import type { Events } from "@/app/types/emitter";

const props = defineProps<{
  load: () => Promise<{ default: Component }>;
  /** The events that open the dialog. */
  events: (keyof Events)[];
}>();

const { t } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");
const snackbar = useSnackbar();
const alive = useIsAlive();
const dialog = shallowRef<Component | null>(null);

let loading = false;
// The last event to arrive while the dialog loads.
let resend: (() => void) | null = null;

// useOverlayRouteDismiss can't close a dialog that hasn't mounted yet.
onScopeDispose(
  useRouter().beforeEach((to, from) => {
    if (to.path !== from.path) resend = null;
  }),
);

const listeners = props.events.map((event) => listen(event));

function listen<K extends keyof Events>(event: K) {
  return useEmitterEvent(event, (payload) => {
    resend = () => emitter?.emit(event, payload);
    if (!loading) void open();
  });
}

async function open() {
  loading = true;
  try {
    const loaded = (await props.load()).default;
    if (!alive.value) return;
    dialog.value = loaded;
  } catch (error) {
    console.error("Failed to load a dialog", error);
    if (resend) snackbar.error(t("common.dialog-load-failed"));
    resend = null;
    loading = false;
    return;
  }
  await nextTick();
  listeners.forEach(({ stop }) => stop());
  resend?.();
}
</script>

<template>
  <component :is="dialog" v-if="dialog" />
</template>
