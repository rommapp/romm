import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerFocus from "./RVirtualScrollerFocus.story.vue";

type DemoArgs = InstanceType<typeof RVirtualScrollerFocus>["$props"];

interface Intro {
  topic: string;
  juice: string;
  tryIt: string;
  code?: string;
}

const introduce = (intro: Intro) => ({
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
      ? { source: { type: "code", language: "ts", code: intro.code } }
      : {}),
  },
});

const meta: Meta<DemoArgs & Record<string, unknown>> = {
  title: "Structural/RVirtualScroller/Focus",
  component: RVirtualScroller,
  parameters: {
    ...a11yTodoRules("scrollable-region-focusable"),
    docs: {
      description: {
        component: [
          "A virtual list deletes whatever scrolls out of its window, and focus used to go with it. These stories show the two rules that keep the web's focus model working at 100,000 items:",
          "",
          "- **The line holding focus stays mounted**, however far it scrolls. Same element, still focused.",
          "- **`keepMounted` keeps one more item's line mounted**, such as the selection or the next place focus is going.",
          "",
          "Every cell is a real button, and the list has one Tab stop.",
        ].join("\n"),
      },
    },
  },
  argTypes: {
    count: {
      control: "radio",
      options: [1_000, 25_000, 100_000],
      description: "How many items the list holds.",
    },
    perLine: {
      control: { type: "range", min: 1, max: 8, step: 1 },
      description: "Cells per line.",
    },
    block: {
      control: "radio",
      options: ["nearest", "center", "start", "end"],
      description:
        "How the view follows focus. `nearest` scrolls only when focus would leave the view; `center` keeps it in the middle.",
    },
    overscanLines: {
      control: { type: "range", min: 0, max: 20, step: 1 },
      description:
        "Lines mounted beyond each edge of the view. A kept line is outside these too.",
    },
    height: { control: { type: "range", min: 200, max: 700, step: 10 } },
    selected: {
      control: "number",
      description: "The selected item, passed as `keepMounted`.",
    },
    keepSelection: {
      control: "boolean",
      description:
        "Pass the selection as `keepMounted`. Off, it is unmounted like any other far item.",
    },
  },
  render: (args, { parameters }) => ({
    components: { RVirtualScrollerFocus },
    setup: () => ({ args, intro: parameters.intro as Intro | undefined }),
    template: `<RVirtualScrollerFocus v-bind="args" :intro="intro" />`,
  }),
};
export default meta;

type Story = StoryObj<typeof meta>;

export const Playground: Story = {
  args: { readout: true, keysPanel: true },
  parameters: {
    controls: {
      include: ["count", "perLine", "block", "overscanLines", "height"],
    },
    ...introduce({
      topic:
        "A list of 100,000 buttons you can drive entirely from the keyboard.",
      juice:
        "Only a few hundred cells exist at any moment, yet it behaves like a plain list: focus is real DOM focus, the focused cell never disappears, there is one Tab stop in and one Tab out, and Home or End reach either end in a single key press.",
      tryIt:
        "Click any cell or Tab into the list, then use the keys listed above. Change the item count, cells per line, or how the view follows (`block`).",
    }),
  },
};

export const FocusSurvivesScrolling: Story = {
  args: { keptPanel: true, overscanLines: 2 },
  parameters: {
    controls: { include: ["overscanLines", "perLine"] },
    ...introduce({
      topic: "Focus an item, scroll it out of sight, and it is still there.",
      juice:
        "A virtual list deletes what scrolls away, and used to delete the focused cell with it: focus fell to the page and the next key press went nowhere. Now the line holding focus is kept outside the window, so the browser never loses it. One focus means at most one kept line.",
      tryIt:
        "Click item 6, then scroll down with the wheel. The big number turns to 1, and the map below it shows the kept line, the lines left out of the DOM, and the window. Scroll back up: the same element, still focused. Lower `overscanLines` to make the window, and the jump, happen sooner.",
    }),
  },
};

export const KeyboardTravel: Story = {
  args: { keysPanel: true, block: "nearest" },
  parameters: {
    controls: { include: ["block", "perLine", "count"] },
    ...introduce({
      topic: "Real focus jumps anywhere in 100,000 items in one key press.",
      juice:
        "Press End on item 0 and focus lands on item 99,999, a cell that did not exist a moment before. Each move keeps the target's line mounted first, waits one tick for it to render, then focuses it and scrolls it into view. No fake focus and no `aria-activedescendant`: one real Tab stop that travels (a roving tabindex).",
      tryIt:
        "Click a cell, hold ↓, then press End and Home. Switch `block` to `center` to keep focus in the middle of the view.",
      code: `// Each key maps to a target index. Edit STEPS to change what a key does.
const STEPS = {
  ArrowDown: (from) => from + perLine,
  PageDown: (from, page) => from + page,
  End: () => count - 1,
};

// One move: keep the target mounted, focus it, then bring it into view.
async function travelTo(index) {
  cursor.value = index;                    // :keep-mounted="cursor"
  await nextTick();                        // its line is in the DOM now
  focusFromInput(cellOf(index), { preventScroll: true });
  scroller.value?.scrollToIndex(index, { block });
}`,
    }),
  },
};

export const KeepMounted: Story = {
  args: { keptPanel: true, selected: 50_000, keepSelection: true },
  parameters: {
    controls: { include: ["selected", "keepSelection"] },
    ...introduce({
      topic: "Keep the selection ready to use, however far away it is.",
      juice:
        "Users pick something, then scroll away or move into another panel. `keepMounted` keeps that item's line in the DOM, so code can focus it, measure it or animate it right now, with no scroll-and-wait. Without it, the item does not exist until you scroll to it.",
      tryIt:
        "Press Focus the selection: focus lands on item 50,000 at once and the list scrolls to it. Press Back to the top, turn `keepSelection` off, and press Focus the selection again: there is nothing to focus.",
    }),
  },
};
