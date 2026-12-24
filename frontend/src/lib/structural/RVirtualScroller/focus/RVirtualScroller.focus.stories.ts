import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerIntro, {
  introduce,
  type StoryIntro,
} from "../RVirtualScrollerIntro.story.vue";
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
          "A virtual list deletes whatever scrolls out of its window, and focus used to go with it. Two rules keep normal focus working at 100,000 items:",
          "",
          "- **The line that holds focus stays mounted**, however far it scrolls. It is the same element, still focused.",
          "- **`keepMounted` keeps one more item's line mounted**, such as the selection or where focus goes next.",
          "",
          "Every cell is a real button, and the list has one Tab stop.",
        ].join("\n"),
      },
    },
  },
  argTypes: {
    count: {
      control: false,
      description:
        "Starting length of the list. Change it with the Items slider in the canvas, which runs on a log scale from 0 to 100,000.",
    },
    perLine: {
      control: { type: "range", min: 1, max: 8, step: 1 },
      description: "Cells per line.",
    },
    block: {
      control: "radio",
      options: ["nearest", "center", "start", "end"],
      description:
        "How the view follows focus. `nearest` scrolls only when focus would leave the view. `center` keeps focus in the middle.",
    },
    overscanLines: {
      control: { type: "range", min: 0, max: 20, step: 1 },
      description:
        "Lines mounted past each edge of the view. A kept line is outside these too.",
    },
    height: { control: { type: "range", min: 200, max: 700, step: 10 } },
    selected: {
      control: "number",
      description: "The selected item, passed as `keepMounted`.",
    },
    keepSelection: {
      control: "boolean",
      description:
        "Pass the selection as `keepMounted`. When off, it unmounts like any other far item.",
    },
  },
  render: (args, { parameters }) => ({
    components: { RVirtualScrollerFocus, RVirtualScrollerIntro },
    setup: () => ({ args, intro: parameters.intro as StoryIntro | undefined }),
    template: `<RVirtualScrollerIntro :intro="intro">
      <RVirtualScrollerFocus v-bind="args" />
    </RVirtualScrollerIntro>`,
  }),
};
export default meta;

type Story = StoryObj<typeof meta>;

export const Playground: Story = {
  args: { readout: true, keysPanel: true },
  parameters: {
    controls: {
      include: ["perLine", "block", "overscanLines", "height"],
    },
    ...introduce({
      topic: "Drive a list of 100,000 buttons from the keyboard.",
      juice:
        "Only a few hundred cells exist at once, but it acts like a plain list. Focus is real DOM focus. The focused cell never disappears. One Tab goes in and one goes out. Home and End reach either end in one key press.",
      tryIt:
        "Click a cell or Tab into the list, then use the keys listed above. Drag Items, change the cells per line, or change how the view follows focus (`block`).",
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
        "A virtual list deletes what scrolls away. It used to delete the focused cell too, so focus fell to the page and the next key press did nothing. Now the line that holds focus stays in the DOM outside the window, and the browser never loses focus. There is one focus, so at most one line is kept.",
      tryIt:
        "Click item 6, then scroll down with the wheel. The big number turns to 1. The map under it shows the kept line, the lines not in the DOM, and the window. Scroll back up: it is the same element, still focused. Lower `overscanLines` and this happens sooner.",
    }),
  },
};

export const KeyboardTravel: Story = {
  args: { keysPanel: true, block: "nearest" },
  parameters: {
    controls: { include: ["block", "perLine"] },
    ...introduce({
      topic: "Move real focus anywhere in 100,000 items with one key press.",
      juice:
        "Press End on item 0 and focus lands on item 99,999, a cell that did not exist a moment before. Each move keeps the target's line mounted, waits one tick for it to render, focuses it, then scrolls it into view. Focus is real, not `aria-activedescendant`. The list has one Tab stop, and it moves with focus (a roving tabindex).",
      tryIt:
        "Click a cell, hold ↓, then press End and Home. Set `block` to `center` to keep focus in the middle of the view.",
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
      topic: "Keep the selection ready, however far away it is.",
      juice:
        "People pick something, then scroll away or move to another panel. `keepMounted` keeps that item's line in the DOM. Code can focus, measure or animate it now, without scrolling there first. Without it, the item does not exist until you scroll to it.",
      tryIt:
        "Press Focus the selection. Focus lands on item 50,000 at once and the list scrolls to it. Press Back to the top, turn `keepSelection` off, and press Focus the selection again. This time there is nothing to focus.",
    }),
  },
};
