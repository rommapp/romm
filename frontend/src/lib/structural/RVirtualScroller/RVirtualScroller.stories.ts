import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScrollerStory from "./RVirtualScroller.story.vue";
import RVirtualScroller from "./RVirtualScroller.vue";
import RVirtualScrollerIntro, {
  introduce,
  type StoryIntro,
} from "./RVirtualScrollerIntro.story.vue";

type DemoArgs = InstanceType<typeof RVirtualScrollerStory>["$props"];

const featured = (intro: StoryIntro, include: string[]) => ({
  layout: "padded",
  controls: { include },
  ...introduce(intro),
});

// The index signature admits argTypes for the component's props that the
// harness doesn't take (`items`, `getItemHeight`, ...).
const meta: Meta<DemoArgs & Record<string, unknown>> = {
  title: "Structural/RVirtualScroller/Features",
  component: RVirtualScroller,
  parameters: {
    // The scroll viewport isn't focusable, so keyboard users can't scroll it.
    ...a11yTodoRules("scrollable-region-focusable"),
    docs: {
      description: {
        component: [
          "A windowed list: however long `items` is, only the rows near the viewport are in the DOM.",
          "",
          "**Use it** for lists or grids too long to mount every row, when you know each row's size up front. **Skip it** for short lists, or for rows whose height you only know after they render.",
          "",
          "```vue",
          '<RVirtualScroller :items="games" :get-item-height="64" :height="480">',
          '  <template #default="{ item, index }">',
          '    <GameRow :game="item" />',
          "  </template>",
          "</RVirtualScroller>",
          "```",
          "",
          "### Rules that bite",
          "",
          "- **It needs a height.** Pass `height`, or put it in a parent that has one. Without one, there is no window.",
          "- **Sizes come first.** `getItemHeight` is a number (every row the same size, the fastest) or a function (called once per item for each new `items` array, never while scrolling). If a row changes size, pass a new `items` array.",
          "- **Give rows a stable key** with `getItemKey` if you insert items at the front. Otherwise every row re-renders.",
          "- **Insets add no scroll room.** `topInset` and `bottomInset` change what `visibleRange` reports and become the scroller's CSS `scroll-padding`, so focus moves and `scrollIntoView` land clear of the chrome. Reserve the space yourself.",
          "- **Pinned things need an opaque background.** Rows scroll under `#sticky` and under section headers.",
          "",
          "### Where things are",
          "",
          "- **Layout:** `perLine` (grid), `orientation`, `mainGap`, `crossGap`, `minContentWidth`, `pageScroll`.",
          "- **Where you are:** `update:viewportRange`, `update:visibleRange`, `update:renderedRange` (the mounted items, `overscanLines` included), `update:activeSection`.",
          "- **Moving:** `scrollToIndex(index, { block, inline, behavior, jumpBeyond })`, which takes the DOM's `scrollIntoView` options, and `scrollTo(px)`. A smooth move animates the whole way and mounts every line it passes. `jumpBeyond` (in screens) jumps to that many screens short of a far target first, then animates the rest. Motion shows the difference.",
          "- **Slots:** `#prepend` scrolls away, `#sticky` pins, `#head` sits above the rows.",
          "- **Sections:** the Sections group.",
          "",
          "To see why something behaves as it does, open Anatomy. It draws the workings next to a real scroller.",
        ].join("\n"),
      },
    },
  },
  argTypes: {
    // Props a control can't edit: the harness supplies them.
    items: {
      control: false,
      description:
        "The array to virtualise. The harness builds it from `itemCount`.",
      table: { type: { summary: "readonly unknown[]" } },
    },
    getItemHeight: {
      control: false,
      description:
        "Main-axis size of an item in px: its height, or its width when horizontal. A number means every item is that size and skips the offset table. A function is called once per item per structural change. The harness derives it from `heightMode` and `shape`; the readout says which it passed.",
      table: {
        type: { summary: "number | ((item, index) => number)" },
      },
    },
    getItemSize: {
      control: false,
      description:
        "Axis-neutral alias of `getItemHeight`. Wins when both are set.",
      table: {
        type: { summary: "number | ((item, index) => number)" },
      },
    },
    orientation: {
      control: "inline-radio",
      options: ["vertical", "horizontal"],
      description:
        "The scroll direction (the main axis). Horizontal lays lines out as columns, puts `#prepend`, `#sticky` and `#head` to their left, and has no `pageScroll`.",
    },
    perLine: {
      control: { type: "range", min: 1, max: 12, step: 1 },
      description:
        "Cells in each line: columns when vertical, rows when horizontal. Lines are what get virtualised.",
    },
    mainGap: {
      control: { type: "range", min: 0, max: 40, step: 2 },
      description: "Pixels between lines, along the scroll direction.",
    },
    crossGap: {
      control: { type: "range", min: 0, max: 40, step: 2 },
      description:
        "Pixels between the cells of a line, across the scroll direction.",
    },
    shape: {
      control: "inline-radio",
      options: ["row", "square", "rectangle"],
      description:
        "What each item looks like. Squares and 3:2 rectangles size themselves from the cell's cross-axis size, so they pass a number.",
      table: { category: "Demo" },
    },
    offsetShift: {
      control: false,
      description:
        "Pixel shift applied to every row after `fromIndex`, for a row animating to a height `getItemHeight` already reports.",
      table: { type: { summary: "{ fromIndex: number; px: number }" } },
    },
    getItemKey: {
      control: false,
      description:
        "Stable key per row. Defaults to the index; pass an id so inserting at the front only mounts the new row.",
      table: { type: { summary: "(item, index) => string | number" } },
    },
    bodyAttrs: {
      control: false,
      description:
        "Attributes for the element wrapping `#head` and the rows, such as `role: 'grid'`.",
      table: { type: { summary: "Record<string, string | number | boolean>" } },
    },
    pageScroll: {
      control: false,
      description:
        "Follow the document's scroll instead of scrolling itself. Set by the PageScroll story only.",
      table: { type: { summary: "boolean" } },
    },
    // Number props: range controls, since the harness passes numbers.
    overscanLines: {
      control: { type: "range", min: 0, max: 25, step: 1 },
      description:
        "Lines kept mounted above and below the viewport. In a grid each line holds `perLine` items.",
    },
    height: {
      control: { type: "range", min: 120, max: 800, step: 20 },
      description: "Viewport height in px.",
    },
    topInset: {
      control: { type: "range", min: 0, max: 200, step: 4 },
      description:
        "Px of chrome over the top edge. Only `visibleRange` skips rows behind it.",
    },
    bottomInset: {
      control: { type: "range", min: 0, max: 200, step: 4 },
      description:
        "Px of chrome over the bottom edge. Only `visibleRange` skips rows behind it.",
    },
    minContentWidth: {
      control: { type: "range", min: 0, max: 800, step: 20 },
      description:
        "Rows narrower than this scroll sideways. Zero turns it off.",
    },
    // Harness controls for the stories below.
    itemCount: {
      control: false,
      description:
        "Starting length of the generated list. Change it with the Items slider in the canvas, which runs on a log scale from 0 to 100,000.",
      table: { category: "Demo" },
    },
    heightMode: {
      control: "inline-radio",
      options: ["fixed", "alternating", "random"],
      description: "Stands in for `getItemHeight`, which a control can't set.",
      table: { category: "Demo" },
    },
    showPrepend: {
      control: "boolean",
      description: "Render the `#prepend` slot.",
      table: { category: "Demo" },
    },
    showSticky: {
      control: "boolean",
      description: "Render the `#sticky` slot.",
      table: { category: "Demo" },
    },
    showHead: {
      control: "boolean",
      description: "Render the `#head` slot.",
      table: { category: "Demo" },
    },
    tint: {
      control: "boolean",
      description: "Colour each row by the range it is in.",
      table: { category: "Demo" },
    },
    stats: {
      control: "boolean",
      description: "Show the live readout of ranges and mounted rows.",
      table: { category: "Demo" },
    },
    methods: {
      control: "boolean",
      description: "Show the `scrollToIndex` controls.",
      table: { category: "Demo" },
    },
    chrome: {
      control: "boolean",
      description:
        "Fixed top bar and bottom nav over the viewport edges, sized by the insets.",
      table: { category: "Demo" },
    },
    reserveSpace: {
      control: "boolean",
      description:
        "Blank space before the first row and after the last, as tall as the insets. Without it the first and last rows start and end under the chrome.",
      table: { category: "Demo" },
    },
  },
  render: (args, { parameters }) => ({
    components: { RVirtualScrollerStory, RVirtualScrollerIntro },
    setup: () => ({ args, intro: parameters.intro as StoryIntro | undefined }),
    template: `<RVirtualScrollerIntro :intro="intro">
      <RVirtualScrollerStory v-bind="args" />
    </RVirtualScrollerIntro>`,
  }),
};

export default meta;

type Story = StoryObj<DemoArgs>;

export const Insets: Story = {
  parameters: featured(
    {
      topic:
        "Tell the list what covers its edges, and it reports only the rows people can see.",
      juice:
        "A pinned toolbar or a phone's bottom nav hides rows that are on screen. `topInset` and `bottomInset` give the size of that chrome, so `visibleRange` leaves the hidden rows out. Code that tracks what people can see, such as cover loading or a position label, then counts the right rows.",
      tryIt:
        "Scroll and watch the amber rows under the hatched edges. They are in `viewportRange` but not in `visibleRange`. Change `topInset` or `bottomInset` and the readout follows.",
      language: "html",
      code: `<!-- A fixed 56px toolbar covers the top. Rows still scroll under it,
     so reserve the room yourself. The insets only correct visibleRange. -->
<RVirtualScroller
  :items="items"
  :get-item-height="48"
  :top-inset="56"
  :bottom-inset="64"
  @update:visible-range="onVisible"
/>`,
    },
    ["topInset", "bottomInset"],
  ),
  args: {
    itemCount: 200,
    overscanLines: 3,
    height: 420,
    topInset: 56,
    bottomInset: 64,
    tint: true,
    stats: true,
  },
};

export const Slots: Story = {
  parameters: featured(
    {
      topic:
        "A header that scrolls away, a toolbar that pins, and column heads, all in the list's own scroll.",
      juice:
        "`#prepend` scrolls away, `#sticky` pins once it reaches the top, and `#head` sits right above the rows. They share one scroll with the rows, so the page needs no second scrollbar. The scroller measures where its rows start (`innerOffsetTop`), so its ranges stay right.",
      tryIt:
        "Scroll down: the prepend band leaves and the sticky band pins. Turn each slot off and watch `innerOffsetTop` change.",
      language: "html",
      code: `<RVirtualScroller :items="items" :get-item-height="48">
  <template #prepend><Hero /></template>   <!-- scrolls away -->
  <template #sticky><Toolbar /></template> <!-- pins once reached -->
  <template #head><ColumnHeads /></template> <!-- just above the rows -->
  <template #default="{ item }"><Row :item="item" /></template>
</RVirtualScroller>`,
    },
    ["showPrepend", "showSticky", "showHead"],
  ),
  args: {
    itemCount: 200,
    overscanLines: 5,
    height: 420,
    showPrepend: true,
    showSticky: true,
    showHead: true,
    stats: true,
  },
};

export const ScrollToIndex: Story = {
  parameters: featured(
    {
      topic: "Jump to any row by its index, and choose where it lands.",
      juice:
        "`scrollToIndex` brings a row into view in one call, even one that is not in the DOM yet. It takes the `block` and `behavior` options of the DOM's `scrollIntoView`. It follows the scroller's `scroll-padding`, so the row lands below a pinned toolbar, not under it.",
      tryIt:
        "Type an index and press Go to index. Try `block` center, then `behavior` smooth. The Landed line says how far from the top the row ended up. Drag Items to 100,000 and press Last: one call, still exact.",
      code: `const scroller = useTemplateRef("scroller");

// With scroll-padding-top: 48px on the scroller, row 150 lands just below a
// 48px pinned toolbar. "center" holds it mid-view.
scroller.value?.scrollToIndex(150, { block: "center", behavior: "smooth" });`,
    },
    ["showPrepend", "showSticky"],
  ),
  args: {
    itemCount: 200,
    overscanLines: 5,
    height: 420,
    showPrepend: true,
    showSticky: true,
    stats: true,
    methods: true,
  },
};

const pageScroll = featured(
  {
    topic: "Let the page scroll, not the list.",
    juice:
      "With `pageScroll` the list has no scroll box. It grows to its full height in the page and follows the document's scroll, the way the gallery works. Fixed chrome still covers the edges, so the insets keep `visibleRange` right. The insets add no room, so turn on `reserveSpace` to keep the first and last rows clear of the chrome.",
    tryIt:
      "Scroll the page to the top, then the bottom. Row 0 starts under the top bar and the last row ends under the bottom nav. Turn on `reserveSpace` and both clear.",
  },
  ["chrome", "reserveSpace", "topInset", "bottomInset"],
);

export const PageScroll: Story = {
  parameters: {
    ...pageScroll,
    layout: "fullscreen",
    docs: {
      ...pageScroll.docs,
      // The page scrolls, so it needs an iframe of its own in the docs page.
      story: { inline: false, iframeHeight: 520 },
    },
  },
  args: {
    pageScroll: true,
    chrome: true,
    reserveSpace: false,
    itemCount: 200,
    overscanLines: 5,
    topInset: 56,
    bottomInset: 64,
    tint: true,
    stats: true,
    methods: true,
  },
};

export const Grid: Story = {
  parameters: featured(
    {
      topic:
        "Lay items out in a grid, and still mount only the lines on screen.",
      juice:
        "`perLine` puts several items on each line, and the scroller windows whole lines. 200 items in 4 columns make 50 lines, and only 7 of them are in the DOM. At 100,000 items it is still 7. When every item is the same size, pass a number: the scroller computes each position directly and builds no offset table.",
      tryIt:
        "Drag Items to 100,000 and watch the mounted count stay put. Change `perLine` and watch the line count. Switch `shape` between square and rectangle.",
      language: "html",
      code: `<!-- 4 cells per line. Each line is 120px tall, so 10,000 items are
     2,500 lines. The last line stays ragged. -->
<RVirtualScroller
  :items="games"
  :get-item-height="120"
  :per-line="4"
  :main-gap="8"
  :cross-gap="8"
  :height="480"
/>`,
    },
    ["perLine", "shape", "mainGap", "crossGap"],
  ),
  args: {
    itemCount: 200,
    perLine: 4,
    mainGap: 8,
    crossGap: 8,
    shape: "square",
    overscanLines: 2,
    height: 420,
    tint: true,
    stats: true,
    methods: true,
  },
};

export const Horizontal: Story = {
  parameters: featured(
    {
      topic: "Scroll sideways with the same component.",
      juice:
        '`orientation="horizontal"` swaps the axes. Lines become columns, the scroll offset is `scrollLeft`, and the item size is a width. The ranges and `scrollToIndex` work the same, so a row of covers needs no second component.',
      tryIt:
        "Scroll sideways, then use Go to index. Raise `perLine` to stack rows in each column.",
      language: "html",
      code: `<!-- The size is now a width. The scroller fills its parent's width. -->
<RVirtualScroller
  :items="games"
  orientation="horizontal"
  :get-item-height="160"
  :main-gap="8"
  :height="220"
/>`,
    },
    ["shape", "perLine"],
  ),
  args: {
    itemCount: 200,
    orientation: "horizontal",
    shape: "rectangle",
    perLine: 1,
    mainGap: 8,
    overscanLines: 2,
    height: 200,
    tint: true,
    stats: true,
    methods: true,
  },
};

export const HorizontalSlotsAndInsets: Story = {
  parameters: featured(
    {
      topic: "Slots and insets work sideways too.",
      juice:
        "Turned sideways, `#prepend` scrolls away to the left, `#sticky` pins to the left edge, and `#head` sits before the first column. `topInset` becomes the left edge and `bottomInset` the right, so columns under the sticky band drop out of `visibleRange`.",
      tryIt:
        "Scroll right: the prepend band leaves, the sticky band pins, and the columns under it turn amber. Jump to an index: it lands just right of the sticky band.",
    },
    ["showPrepend", "showSticky", "showHead", "topInset", "bottomInset"],
  ),
  args: {
    itemCount: 200,
    orientation: "horizontal",
    shape: "square",
    perLine: 2,
    mainGap: 8,
    crossGap: 8,
    overscanLines: 2,
    height: 260,
    topInset: 64,
    bottomInset: 48,
    showPrepend: true,
    showSticky: true,
    showHead: true,
    tint: true,
    stats: true,
    methods: true,
  },
};

export const Playground: Story = {
  parameters: {
    layout: "padded",
    ...introduce({
      topic: "Every option at once.",
      juice:
        "Try the combinations the other stories keep apart: uneven row heights with insets, slots over a grid, or a narrow list that scrolls sideways (`minContentWidth`).",
      tryIt:
        "Set `heightMode` to random, turn on the slots, and jump around with scrollToIndex.",
    }),
  },
  args: {
    itemCount: 200,
    heightMode: "fixed",
    overscanLines: 3,
    height: 420,
    topInset: 0,
    bottomInset: 0,
    minContentWidth: 0,
    showPrepend: false,
    showSticky: false,
    showHead: false,
    tint: true,
    stats: true,
    methods: true,
  },
};
