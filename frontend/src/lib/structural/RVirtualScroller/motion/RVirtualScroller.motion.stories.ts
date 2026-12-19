import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerIntro, {
  introduce,
  type StoryIntro,
} from "../RVirtualScrollerIntro.story.vue";
import RVirtualScrollerLongMove from "./RVirtualScrollerLongMove.story.vue";

type DemoArgs = InstanceType<typeof RVirtualScrollerLongMove>["$props"];

const meta: Meta<DemoArgs & Record<string, unknown>> = {
  title: "Structural/RVirtualScroller/Motion",
  component: RVirtualScroller,
  parameters: {
    ...a11yTodoRules("scrollable-region-focusable"),
    docs: {
      description: {
        component: [
          "How the scroller moves when code asks it to. `scrollToIndex` does exactly what it is asked: a smooth move or a glide animates the whole way, however far.",
          "",
          "That is honest, and at 100,000 items it is expensive. Every frame of the animation moves the window, so the scroller mounts the lines it passes and throws them away a frame later. `jumpBeyond` is the equipment to avoid it: jump to that many screens short of a far target, then animate the rest.",
        ].join("\n"),
      },
    },
  },
  argTypes: {
    count: {
      control: false,
      description:
        "Starting length of the list. Change it with the Items slider in the canvas.",
    },
    move: {
      control: "radio",
      options: ["glide", "native smooth"],
      description:
        "`glide` is the scroller's own linear glide (`glideMs`). `native smooth` hands the move to the browser (`behavior: 'smooth'`).",
    },
    glideMs: {
      control: { type: "range", min: 200, max: 4000, step: 100 },
      description: "How long a glide takes, in ms.",
    },
    jumpAhead: {
      control: "radio",
      options: ["off", "1 screen", "3 screens"],
      description:
        "The `jumpBeyond` option. Off animates the whole way. Otherwise a far move jumps to that many screens short of the target first.",
    },
    weight: {
      control: "radio",
      options: ["light", "game card"],
      description:
        "What each item costs to mount: one element, or a card with a cover, a title and a few lines of details.",
    },
    perLine: { control: { type: "range", min: 1, max: 8, step: 1 } },
    overscanLines: { control: { type: "range", min: 0, max: 20, step: 1 } },
    height: { control: { type: "range", min: 200, max: 700, step: 10 } },
  },
  render: (args, { parameters }) => ({
    components: { RVirtualScrollerLongMove, RVirtualScrollerIntro },
    setup: () => ({ args, intro: parameters.intro as StoryIntro | undefined }),
    template: `<RVirtualScrollerIntro :intro="intro">
      <RVirtualScrollerLongMove v-bind="args" />
    </RVirtualScrollerIntro>`,
  }),
};
export default meta;

type Story = StoryObj<typeof meta>;

export const LongMove: Story = {
  args: { jumpAhead: "off", move: "glide", glideMs: 1500 },
  parameters: {
    controls: {
      include: ["jumpAhead", "move", "glideMs", "weight", "overscanLines"],
    },
    ...introduce({
      topic:
        "A long animated move mounts every line it passes. Here is the bill, and the way out.",
      juice:
        "Ask for a smooth trip to the end of 100,000 games and the scroller takes it, frame by frame. Each frame moves the window, so it mounts a fresh set of game cards, paints them, and drops them a frame later. Nobody sees them. On a phone that adds up to thousands of cards and tens of thousands of DOM nodes in a second or two, which is enough to crash it. `jumpBeyond` keeps the motion and drops the waste: it jumps to near the target, then animates only the last stretch.",
      tryIt:
        "Press Go to the last item and watch the count climb. Then set `jumpAhead` to 1 screen and go back to the top. Each move adds a row to the table, so you can compare lines mounted, DOM nodes and the longest frame side by side. Try `native smooth` too: the browser's own animation pays the same bill.",
      code: `// Animates the whole way: every line on the way is mounted for a frame.
scroller.value?.scrollToIndex(99_999, { glideMs: 1500 });

// Jumps to one screen short of the target, then glides the last screen.
scroller.value?.scrollToIndex(99_999, { glideMs: 1500, jumpBeyond: 1 });`,
    }),
  },
};
