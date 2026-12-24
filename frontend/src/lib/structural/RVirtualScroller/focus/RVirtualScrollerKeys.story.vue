<script setup lang="ts">
defineProps<{ tabStop: number; focus: string }>();

const KEYS = [
  { keys: ["←", "→"], does: "one item" },
  { keys: ["↑", "↓"], does: "one line, same column" },
  { keys: ["PageUp", "PageDown"], does: "one screen" },
  { keys: ["Home", "End"], does: "first and last item" },
  { keys: ["Tab"], does: "leaves the list in one press" },
];
</script>

<template>
  <section class="keys" aria-label="Keyboard">
    <dl class="keys__list">
      <div v-for="row in KEYS" :key="row.does" class="keys__row">
        <dt>
          <kbd v-for="key in row.keys" :key="key">{{ key }}</kbd>
        </dt>
        <dd>{{ row.does }}</dd>
      </div>
    </dl>
    <p class="keys__status">
      Focus: {{ focus }}. The one Tab stop is item
      {{ tabStop.toLocaleString() }}.
    </p>
  </section>
</template>

<style scoped>
.keys {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  padding: var(--r-space-3) var(--r-space-4);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-md);
  background: var(--r-color-bg-elevated);
  font-size: var(--r-font-size-sm);
}

.keys__list {
  display: grid;
  gap: var(--r-space-1);
  margin: 0;
}

.keys__row {
  display: grid;
  grid-template-columns: 180px 1fr;
  align-items: center;
}

.keys__row dt {
  display: flex;
  gap: var(--r-space-1);
}

.keys__row dd {
  margin: 0;
  color: var(--r-color-fg-secondary);
}

kbd {
  padding: 1px var(--r-space-2);
  border: 1px solid var(--r-color-border-strong);
  border-bottom-width: 2px;
  border-radius: var(--r-radius-sm);
  background: var(--r-color-bg);
  font: inherit;
  font-size: var(--r-font-size-xs);
}

.keys__status {
  margin: 0;
}
</style>
