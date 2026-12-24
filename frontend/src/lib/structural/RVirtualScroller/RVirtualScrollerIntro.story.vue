<script lang="ts">
export interface StoryIntro {
  topic: string;
  juice: string;
  tryIt: string;
  code?: string;
  language?: string;
}

export function introduce(intro: StoryIntro) {
  return {
    intro,
    docs: {
      description: {
        story: [
          `**${intro.topic}**`,
          "",
          `**The juice.** ${intro.juice}`,
          "",
          `**Try it.** ${intro.tryIt}`,
        ].join("\n"),
      },
      ...(intro.code
        ? {
            source: {
              type: "code",
              language: intro.language ?? "ts",
              code: intro.code,
            },
          }
        : {}),
    },
  };
}
</script>

<script setup lang="ts">
defineProps<{ intro?: StoryIntro | undefined }>();

const spans = (text: string) =>
  text.split("`").map((part, i) => ({ text: part, code: i % 2 === 1 }));
</script>

<template>
  <div class="intro-stack">
    <header v-if="intro" class="intro">
      <h3 class="intro__topic">{{ intro.topic }}</h3>
      <p>
        <strong>The juice.</strong>
        <template v-for="(part, i) in spans(intro.juice)" :key="i">
          <code v-if="part.code">{{ part.text }}</code>
          <template v-else>{{ part.text }}</template>
        </template>
      </p>
      <p>
        <strong>Try it.</strong>
        <template v-for="(part, i) in spans(intro.tryIt)" :key="i">
          <code v-if="part.code">{{ part.text }}</code>
          <template v-else>{{ part.text }}</template>
        </template>
      </p>
    </header>
    <slot />
  </div>
</template>

<style scoped>
.intro-stack {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-4);
}

.intro {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  max-width: 640px;
  font-size: var(--r-font-size-sm);
  line-height: var(--r-line-height-relaxed);
  color: var(--r-color-fg);
}

.intro p {
  margin: 0;
  color: var(--r-color-fg-secondary);
}

.intro strong {
  margin-inline-end: 0.3em;
  color: var(--r-color-fg);
}

.intro code {
  padding: 0 var(--r-space-1);
  border-radius: var(--r-radius-sm);
  background: color-mix(in srgb, var(--r-color-fg) 10%, transparent);
  color: var(--r-color-fg);
  font-size: 0.92em;
}

.intro__topic {
  margin: 0;
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
}
</style>
