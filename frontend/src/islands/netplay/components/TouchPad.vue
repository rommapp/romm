<script setup lang="ts">
// TouchPad: the on-screen controls of a console. A thumb can slide across the
// d-pad and the stick without lifting; every button takes its own finger.
import {
  PAD,
  type PadButton,
  type PadLayout,
  type TouchState,
} from "@rommapp/netplay";
import { computed, reactive, ref } from "vue";
import { useI18n } from "vue-i18n";
import { RButton, RIcon } from "@/lib";

defineOptions({ inheritAttrs: false });

defineProps<{ layout: PadLayout }>();
const emit = defineEmits<{ change: [state: TouchState] }>();

const { t } = useI18n();

const DPAD = [
  { way: "up", bit: PAD.up, icon: "mdi-chevron-up", label: "netplay.up" },
  {
    way: "left",
    bit: PAD.left,
    icon: "mdi-chevron-left",
    label: "netplay.left",
  },
  {
    way: "right",
    bit: PAD.right,
    icon: "mdi-chevron-right",
    label: "netplay.right",
  },
  {
    way: "down",
    bit: PAD.down,
    icon: "mdi-chevron-down",
    label: "netplay.down",
  },
] as const;

/** How far from the middle a thumb must be, as a share of the radius. */
const DEADZONE = 0.25;
/** The d-pad's diagonals start where the smaller axis is this share of the larger. */
const DIAGONAL = 0.42;

const held = reactive(new Map<string, PadButton>());
const ways = ref(0);
const stick = reactive({ x: 0, y: 0 });

const knob = computed(() => ({
  transform: `translate(${stick.x * 50}%, ${stick.y * 50}%)`,
}));

function changed() {
  let buttons = ways.value;
  let rx = 0;
  let ry = 0;
  for (const { bit, stick: pushed } of held.values()) {
    if (bit !== undefined) buttons |= 1 << bit;
    rx ||= pushed?.rx ?? 0;
    ry ||= pushed?.ry ?? 0;
  }
  emit("change", { buttons, x: stick.x, y: stick.y, rx, ry });
}

/** Where the pointer sits on the element, from -1 to 1 each way. */
function offset(event: PointerEvent) {
  const box = (event.currentTarget as HTMLElement).getBoundingClientRect();
  return {
    x: ((event.clientX - box.left) / box.width) * 2 - 1,
    y: ((event.clientY - box.top) / box.height) * 2 - 1,
  };
}

function capture(event: PointerEvent) {
  try {
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  } catch {
    // The finger lifted before this ran, and its release is on the way.
  }
}

function isDown(event: PointerEvent) {
  return (event.currentTarget as HTMLElement).hasPointerCapture(
    event.pointerId,
  );
}

function steer(event: PointerEvent) {
  if (!isDown(event)) return;
  const { x, y } = offset(event);
  const reach = Math.max(Math.abs(x), Math.abs(y));
  let next = 0;
  if (reach > DEADZONE) {
    for (const { way, bit } of DPAD) {
      const along = { up: -y, down: y, left: -x, right: x }[way];
      if (along > reach * DIAGONAL) next |= 1 << bit;
    }
  }
  if (next === ways.value) return;
  ways.value = next;
  changed();
}

function tilt(event: PointerEvent) {
  if (!isDown(event)) return;
  const { x, y } = offset(event);
  const length = Math.max(1, Math.hypot(x, y));
  Object.assign(stick, { x: x / length, y: y / length });
  changed();
}

function centreDpad() {
  ways.value = 0;
  changed();
}

function centreStick() {
  Object.assign(stick, { x: 0, y: 0 });
  changed();
}

function press(button: PadButton, event: PointerEvent) {
  capture(event);
  held.set(button.label, button);
  changed();
}

function release(button: PadButton) {
  if (held.delete(button.label)) changed();
}
</script>

<template>
  <div
    class="touch-pad"
    role="group"
    :aria-label="t('netplay.controls')"
    v-bind="$attrs"
    @contextmenu.prevent
  >
    <div v-if="layout.shoulders.length" class="touch-pad__shoulders">
      <RButton
        v-for="button in layout.shoulders"
        :key="button.label"
        variant="translucent"
        class="touch-pad__button"
        :class="{ 'touch-pad__button--held': held.has(button.label) }"
        @pointerdown.stop.prevent="press(button, $event)"
        @pointerup.stop="release(button)"
        @pointercancel.stop="release(button)"
        @lostpointercapture="release(button)"
      >
        {{ button.label }}
      </RButton>
    </div>

    <div class="touch-pad__steering">
      <div
        v-if="layout.analog"
        class="touch-pad__stick"
        role="img"
        :aria-label="t('netplay.stick')"
        @pointerdown.stop.prevent="
          capture($event);
          tilt($event);
        "
        @pointermove="tilt"
        @pointerup="centreStick"
        @pointercancel="centreStick"
      >
        <span class="touch-pad__knob" :style="knob" />
      </div>
      <div
        class="touch-pad__dpad"
        :class="{ 'touch-pad__dpad--small': layout.analog }"
        @pointerdown.stop.prevent="
          capture($event);
          steer($event);
        "
        @pointermove="steer"
        @pointerup="centreDpad"
        @pointercancel="centreDpad"
      >
        <span
          v-for="{ way, bit, icon, label } in DPAD"
          :key="way"
          class="touch-pad__way"
          :class="[
            `touch-pad__way--${way}`,
            { 'touch-pad__way--held': ways & (1 << bit) },
          ]"
          role="img"
          :aria-label="t(label)"
        >
          <RIcon :icon="icon" :size="layout.analog ? 18 : 26" />
        </span>
      </div>
    </div>

    <div class="touch-pad__system">
      <RButton
        v-for="button in layout.system"
        :key="button.label"
        size="small"
        variant="translucent"
        class="touch-pad__button"
        :class="{ 'touch-pad__button--held': held.has(button.label) }"
        @pointerdown.stop.prevent="press(button, $event)"
        @pointerup.stop="release(button)"
        @pointercancel.stop="release(button)"
        @lostpointercapture="release(button)"
      >
        {{ button.label }}
      </RButton>
    </div>

    <div class="touch-pad__face">
      <div v-for="(row, i) in layout.face" :key="i" class="touch-pad__row">
        <RButton
          v-for="button in row"
          :key="button.label"
          variant="translucent"
          class="touch-pad__button touch-pad__button--round"
          :class="{ 'touch-pad__button--held': held.has(button.label) }"
          @pointerdown.stop.prevent="press(button, $event)"
          @pointerup.stop="release(button)"
          @pointercancel.stop="release(button)"
          @lostpointercapture="release(button)"
        >
          {{ button.label }}
        </RButton>
      </div>
    </div>
  </div>
</template>

<style scoped>
.touch-pad {
  display: grid;
  grid-template-areas:
    "shoulders shoulders shoulders"
    "steering system face";
  grid-template-columns: auto 1fr auto;
  align-items: end;
  gap: 12px;
  width: 100%;
  /* The stage is black in both themes, so the controls use the overlay colours. */
  background: var(--r-color-canvas-bg);
  touch-action: none;
  user-select: none;
  -webkit-touch-callout: none;
}
.touch-pad__shoulders {
  grid-area: shoulders;
  display: flex;
  justify-content: space-between;
}
.touch-pad__steering {
  grid-area: steering;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.touch-pad__system {
  grid-area: system;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}
.touch-pad__face {
  grid-area: face;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.touch-pad__row {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.touch-pad .touch-pad__button {
  min-width: 48px;
  height: 48px;
  background-color: var(--r-color-overlay-border);
  color: var(--r-color-overlay-fg);
  touch-action: none;
}
.touch-pad .touch-pad__system .touch-pad__button {
  height: 36px;
}
.touch-pad .touch-pad__button--round {
  width: 56px;
  height: 56px;
  border-radius: 50%;
}
.touch-pad .touch-pad__button.touch-pad__button--held {
  background-color: var(--r-color-brand-primary-solid);
  color: var(--r-color-overlay-fg);
}
.touch-pad__dpad {
  position: relative;
  width: 144px;
  height: 144px;
  touch-action: none;
}
.touch-pad__dpad--small {
  width: 90px;
  height: 90px;
}
.touch-pad__way {
  position: absolute;
  display: grid;
  place-items: center;
  width: 34%;
  height: 34%;
  border: 1px solid var(--r-color-overlay-border);
  border-radius: var(--r-radius-md);
  background-color: var(--r-color-overlay-border);
  color: var(--r-color-overlay-fg);
  pointer-events: none;
}
.touch-pad__way.touch-pad__way--held {
  background-color: var(--r-color-brand-primary-solid);
  color: var(--r-color-overlay-fg);
}
.touch-pad__way--up {
  top: 0;
  left: 33%;
}
.touch-pad__way--left {
  top: 33%;
  left: 0;
}
.touch-pad__way--right {
  top: 33%;
  right: 0;
}
.touch-pad__way--down {
  bottom: 0;
  left: 33%;
}
.touch-pad__stick {
  display: grid;
  place-items: center;
  width: 120px;
  height: 120px;
  border: 1px solid var(--r-color-overlay-border-strong);
  border-radius: 50%;
  background: var(--r-color-overlay-border);
  touch-action: none;
}
.touch-pad__knob {
  width: 50%;
  height: 50%;
  border-radius: 50%;
  background: var(--r-color-brand-primary);
  pointer-events: none;
}
</style>
