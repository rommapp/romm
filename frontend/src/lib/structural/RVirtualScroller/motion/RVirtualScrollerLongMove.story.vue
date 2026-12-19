<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import RButton from "@/lib/primitives/RButton/RButton.vue";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerCount from "../RVirtualScrollerCount.story.vue";
import { VIRTUAL_SCROLLER_LINE_ATTRIBUTE } from "../RVirtualScrollerLine";

export type JumpAhead = "off" | "1 screen" | "3 screens";
export type MoveKind = "glide" | "native smooth";
export type CellWeight = "light" | "game card";

const props = withDefaults(
  defineProps<{
    count?: number;
    perLine?: number;
    height?: number;
    overscanLines?: number;
    move?: MoveKind;
    glideMs?: number;
    jumpAhead?: JumpAhead;
    weight?: CellWeight;
  }>(),
  {
    count: 100_000,
    perLine: 4,
    height: 420,
    overscanLines: 4,
    move: "glide",
    glideMs: 1500,
    jumpAhead: "off",
    weight: "game card",
  },
);

interface Run {
  id: number;
  setting: string;
  lines: number;
  nodes: number;
  longestMs: number;
  slowFrames: number;
  ms: number;
}

const CELL = 120;
const GAP = 8;
const SLOW_FRAME_MS = 50;
const SETTLED_FRAMES = 12;
const MAX_RUN_MS = 15_000;

const total = ref(props.count);
watch(
  () => props.count,
  (n) => (total.value = n),
);
const items = computed(() => Array.from({ length: total.value }, (_, n) => n));

const scroller = ref<InstanceType<typeof RVirtualScroller> | null>(null);
const runs = ref<Run[]>([]);
const running = ref(false);
const live = ref({ lines: 0, nodes: 0 });

const jumpBeyond = computed(() =>
  props.jumpAhead === "off"
    ? undefined
    : props.jumpAhead === "1 screen"
      ? 1
      : 3,
);
const setting = computed(
  () =>
    `${props.move === "glide" ? `glide ${props.glideMs}ms` : "native smooth"}, jump ahead ${props.jumpAhead}`,
);

let observer: MutationObserver | null = null;
function countAdded(records: MutationRecord[]) {
  if (!running.value) return;
  for (const record of records) {
    for (const node of record.addedNodes) {
      if (!(node instanceof Element)) continue;
      live.value.nodes += 1 + node.getElementsByTagName("*").length;
      if (node.hasAttribute(VIRTUAL_SCROLLER_LINE_ATTRIBUTE))
        live.value.lines += 1;
      live.value.lines += node.querySelectorAll(
        `[${VIRTUAL_SCROLLER_LINE_ATTRIBUTE}]`,
      ).length;
    }
  }
}
onMounted(() => {
  const root = scroller.value?.containerEl;
  if (!root) return;
  observer = new MutationObserver(countAdded);
  observer.observe(root, { childList: true, subtree: true });
});
onBeforeUnmount(() => observer?.disconnect());

let runId = 0;
function goTo(index: number) {
  const list = scroller.value;
  if (!list || running.value || total.value === 0) return;
  running.value = true;
  live.value = { lines: 0, nodes: 0 };
  const label = setting.value;
  const startedAt = performance.now();
  let last = startedAt;
  let longest = 0;
  let slow = 0;
  let still = 0;
  let previous = list.scrollTop;

  const frame = (now: number) => {
    const delta = now - last;
    last = now;
    longest = Math.max(longest, delta);
    if (delta > SLOW_FRAME_MS) slow += 1;
    still = list.scrollTop === previous ? still + 1 : 0;
    previous = list.scrollTop;
    if (still < SETTLED_FRAMES && now - startedAt < MAX_RUN_MS) {
      requestAnimationFrame(frame);
      return;
    }
    running.value = false;
    runs.value = [
      {
        id: ++runId,
        setting: label,
        lines: live.value.lines,
        nodes: live.value.nodes,
        longestMs: Math.round(longest),
        slowFrames: slow,
        ms: Math.round(now - startedAt - still * 16.7),
      },
      ...runs.value,
    ].slice(0, 6);
  };

  list.scrollToIndex(Math.min(index, total.value - 1), {
    behavior: props.move === "native smooth" ? "smooth" : "instant",
    glideMs: props.move === "glide" ? props.glideMs : 0,
    jumpBeyond: jumpBeyond.value,
  });
  requestAnimationFrame(frame);
}

const latest = computed(() => runs.value[0]);
const hero = computed(() =>
  running.value ? live.value.lines : (latest.value?.lines ?? 0),
);
const heroNodes = computed(() =>
  running.value ? live.value.nodes : (latest.value?.nodes ?? 0),
);
const fmt = (n: number) => n.toLocaleString();
</script>

<template>
  <div class="long-move">
    <div class="long-move__frame">
      <RVirtualScroller
        ref="scroller"
        :items="items"
        :get-item-size="CELL"
        :per-line="perLine"
        :main-gap="GAP"
        :cross-gap="GAP"
        :overscan-lines="overscanLines"
        :height="height"
      >
        <template #default="{ index }">
          <div v-if="weight === 'light'" class="long-move__light">
            {{ fmt(index) }}
          </div>
          <article v-else class="long-move__card">
            <div class="long-move__cover">
              <span class="long-move__badge">{{
                index % 7 === 0 ? "new" : ""
              }}</span>
            </div>
            <h4 class="long-move__title">Game {{ fmt(index) }}</h4>
            <ul class="long-move__meta">
              <li>{{ 1985 + (index % 40) }}</li>
              <li>{{ ["RPG", "Action", "Puzzle", "Racing"][index % 4] }}</li>
              <li>
                <span
                  v-for="star in 5"
                  :key="star"
                  class="long-move__star"
                  :data-on="star <= (index % 5) + 1 || undefined"
                />
              </li>
            </ul>
          </article>
        </template>
      </RVirtualScroller>
    </div>

    <div class="long-move__side">
      <RVirtualScrollerCount v-model="total" />

      <div class="long-move__actions">
        <RButton :disabled="running" @click="goTo(total - 1)">
          Go to the last item
        </RButton>
        <RButton variant="outlined" :disabled="running" @click="goTo(0)">
          Back to the top
        </RButton>
      </div>

      <section class="long-move__meter" aria-label="Cost of the last move">
        <p class="long-move__hero">{{ fmt(hero) }}</p>
        <p class="long-move__caption">
          lines mounted
          {{ running ? "so far in this move" : "in the last move" }} ({{
            fmt(heroNodes)
          }}
          DOM nodes created)
        </p>
        <p class="long-move__setting">
          {{ running ? "Moving: " : "Next move: " }}{{ setting }}
        </p>
      </section>

      <table v-if="runs.length" class="long-move__runs">
        <caption>
          Recent moves, newest first
        </caption>
        <thead>
          <tr>
            <th scope="col">Setting</th>
            <th scope="col">Lines</th>
            <th scope="col">Nodes</th>
            <th scope="col">Longest frame</th>
            <th scope="col">Frames over {{ SLOW_FRAME_MS }}ms</th>
            <th scope="col">Time</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="run in runs" :key="run.id" data-run>
            <th scope="row">{{ run.setting }}</th>
            <td data-lines>{{ fmt(run.lines) }}</td>
            <td>{{ fmt(run.nodes) }}</td>
            <td>{{ run.longestMs }}ms</td>
            <td>{{ run.slowFrames }}</td>
            <td>{{ fmt(run.ms) }}ms</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.long-move {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-5);
  align-items: flex-start;
  color: var(--r-color-fg);
  font-size: var(--r-font-size-sm);
}

.long-move__frame {
  width: 520px;
  border: 1px solid var(--r-color-border-strong);
  border-radius: var(--r-radius-md);
  padding-inline: var(--r-space-2);
  background: var(--r-color-bg-elevated);
}

.long-move__side {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  width: 380px;
}

.long-move__actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2);
}

.long-move__meter {
  padding: var(--r-space-4);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
}

.long-move__meter p {
  margin: 0;
}

.long-move__hero {
  font-size: 48px;
  font-weight: var(--r-font-weight-bold);
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.long-move__caption,
.long-move__setting {
  color: var(--r-color-fg-secondary);
}

.long-move__setting {
  margin-top: var(--r-space-2) !important;
}

.long-move__runs {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--r-font-size-xs);
  font-variant-numeric: tabular-nums;
}

.long-move__runs caption {
  text-align: start;
  padding-bottom: var(--r-space-1);
  color: var(--r-color-fg-secondary);
}

.long-move__runs th,
.long-move__runs td {
  padding: var(--r-space-1) var(--r-space-2);
  border-bottom: 1px solid var(--r-color-border);
  text-align: end;
}

.long-move__runs th[scope="row"],
.long-move__runs thead th:first-child {
  text-align: start;
  font-weight: var(--r-font-weight-normal);
}

.long-move__light {
  display: grid;
  place-items: center;
  height: 100%;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-sm);
  font-variant-numeric: tabular-nums;
}

.long-move__card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  height: 100%;
  overflow: hidden;
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-sm);
  background: var(--r-color-bg);
}

.long-move__cover {
  flex: 1;
  background: linear-gradient(
    135deg,
    color-mix(in srgb, var(--r-color-brand-primary) 45%, var(--r-color-bg)),
    color-mix(in srgb, var(--r-color-info) 30%, var(--r-color-bg))
  );
}

.long-move__badge {
  display: inline-block;
  margin: 4px;
  font-size: 10px;
  text-transform: uppercase;
}

.long-move__title {
  margin: 0;
  padding-inline: 6px;
  font-size: var(--r-font-size-xs);
  font-weight: var(--r-font-weight-semibold);
}

.long-move__meta {
  display: flex;
  gap: 6px;
  margin: 0;
  padding: 0 6px 6px;
  list-style: none;
  font-size: 10px;
  color: var(--r-color-fg-secondary);
}

.long-move__star {
  display: inline-block;
  width: 5px;
  height: 5px;
  margin-inline-end: 1px;
  border-radius: 50%;
  background: var(--r-color-border-strong);
}

.long-move__star[data-on] {
  background: var(--r-color-fg);
}
</style>
