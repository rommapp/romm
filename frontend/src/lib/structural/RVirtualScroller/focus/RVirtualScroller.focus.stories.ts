import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerFocus from "./RVirtualScrollerFocus.story.vue";

type DemoArgs = InstanceType<typeof RVirtualScrollerFocus>["$props"];

const meta: Meta<DemoArgs & Record<string, unknown>> = {
  title: "Structural/RVirtualScroller/Focus",
  component: RVirtualScroller,
  parameters: {
    ...a11yTodoRules("scrollable-region-focusable"),
    docs: {
      description: {
        component: [
          "A virtual list tears down what scrolls out of the window. Two rules keep the web's focus model working anyway.",
          "",
          "- **The line holding focus stays mounted.** Focus an item, scroll it far away, and the same element is still in the DOM and still focused. Scroll back and it is the same node, not a new one. Focus moving out of the list lets the line go; the page losing focus does not.",
          "- **`keepMounted` keeps one more item's line mounted**, such as the selection or a roving `tabindex` stop. Set it before focusing an item that is not mounted yet: the line mounts on the next tick, then `focus({ preventScroll: true })` and `scrollToIndex` bring it in.",
          "",
          "Kept lines sit in the DOM in line order, so Tab and screen readers meet them where they belong. `renderedRange` still reports the window alone.",
          "",
          "In the harness every cell is a real button with one Tab stop (the cursor). Kept cells are tinted, and the readout counts lines off the DOM.",
        ].join("\n"),
      },
      source: {
        type: "code",
        language: "ts",
        code: `// Move real focus to an item that may be far outside the window.
cursor.value = index;                      // :keep-mounted="cursor"
await nextTick();                          // its line is mounted now
cellOf(index)?.focus({ preventScroll: true });
scroller.value?.scrollToIndex(index, { block: "nearest" });`,
      },
    },
  },
  argTypes: {
    count: {
      control: "radio",
      options: [1_000, 25_000, 100_000],
      table: { category: "Demo" },
    },
    perLine: { control: { type: "range", min: 1, max: 8, step: 1 } },
    keepMounted: {
      control: "number",
      description:
        "An item whose line stays mounted. Leave empty to keep the cursor.",
    },
    block: {
      control: "radio",
      options: ["nearest", "center", "start", "end"],
      description: "How `scrollToIndex` brings the cursor in.",
    },
    overscanLines: { control: { type: "range", min: 0, max: 20, step: 1 } },
    height: {
      control: { type: "range", min: 200, max: 700, step: 10 },
      table: { category: "Demo" },
    },
    readout: { control: "boolean", table: { category: "Demo" } },
  },
  render: (args) => ({
    components: { RVirtualScrollerFocus },
    setup: () => ({ args }),
    template: `<RVirtualScrollerFocus v-bind="args" />`,
  }),
};
export default meta;

type Story = StoryObj<typeof meta>;

export const Playground: Story = {
  args: { count: 100_000 },
};

export const FocusSurvivesScrolling: Story = {
  args: { count: 100_000, perLine: 4, overscanLines: 2 },
  parameters: {
    docs: {
      description: {
        story:
          "Click item 6, then scroll far away with the wheel and come back. Its line stays mounted the whole time (the readout lists it under kept lines), so it is the same element, still focused.",
      },
    },
  },
};

export const KeyboardTravel: Story = {
  args: { count: 100_000, perLine: 4 },
  parameters: {
    docs: {
      description: {
        story:
          "Click any cell, then hold an arrow. Real focus moves from cell to cell: arrows step an item or a line, PageUp and PageDown a screen, Home and End the ends of 100,000 items. Each move keeps the target's line mounted first, then focuses it.",
      },
    },
  },
};

export const KeepMounted: Story = {
  args: { count: 100_000, perLine: 4, keepMounted: 50_000 },
  parameters: {
    docs: {
      description: {
        story:
          "`keepMounted` is 50,000, far below the window. Its line is in the DOM, hatched in the legend's kept colour, ready to take focus, while the window holds only what is near the top. Scroll down to it, or change `keepMounted` in the controls.",
      },
    },
  },
};
