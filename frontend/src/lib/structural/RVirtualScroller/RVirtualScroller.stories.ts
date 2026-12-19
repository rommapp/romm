import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScrollerStory from "./RVirtualScroller.story.vue";
import RVirtualScroller from "./RVirtualScroller.vue";

type DemoArgs = InstanceType<typeof RVirtualScrollerStory>["$props"];

// Harness-only controls. The component's own props stay live in every story.
const HARNESS_ARGS = [
  "itemCount",
  "heightMode",
  "showPrepend",
  "showSticky",
  "showHead",
  "tint",
  "stats",
  "methods",
  "chrome",
  "reserveSpace",
  "shape",
] as const;

// Each story shows the harness controls for its own concept and hides the rest.
function only(...keep: (typeof HARNESS_ARGS)[number][]) {
  return Object.fromEntries(
    HARNESS_ARGS.filter((name) => !keep.includes(name)).map((name) => [
      name,
      { table: { disable: true } },
    ]),
  );
}

// The harness renders these stories, so the code panel shows what a consumer
// would write instead.
function usage(code: string) {
  return {
    layout: "padded",
    docs: { source: { code, language: "html", type: "code" } },
  } as const;
}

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
          "**Use it** for lists or grids long enough that mounting every row is slow, when you can say each row's size up front. **Skip it** for short lists, or rows whose height is only known after they render.",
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
          "- **It needs a height.** Pass `height`, or put it in a parent that has one. Without one there is nothing to window against.",
          "- **Sizes come first.** `getItemHeight` is a number (every row the same, fastest) or a function (one call per item per new `items` array, never while scrolling). If a row can change size, bump `items` by reference.",
          "- **Give rows a stable key** with `getItemKey` if items are ever inserted at the front, or every row re-patches.",
          "- **Insets add no scroll room.** `topInset` and `bottomInset` only change what `visibleRange` reports. Reserve the space yourself.",
          "- **Pinned things need an opaque background.** Rows scroll under `#sticky` and under section headers.",
          "",
          "### Where things are",
          "",
          "- **Layout:** `perLine` (grid), `orientation`, `mainGap`, `crossGap`, `minContentWidth`, `pageScroll`.",
          "- **Where you are:** `update:viewportRange`, `update:visibleRange`, `update:renderedRange` (the mounted items, `overscanLines` included), `update:activeSection`.",
          "- **Moving:** `scrollToIndex(index, { block, inline, behavior, glideMs })`, the DOM's `scrollIntoView` options plus a linear glide, and `scrollTo(px)`.",
          "- **Slots:** `#prepend` scrolls away, `#sticky` pins, `#head` sits above the rows.",
          "- **Sections:** the Sections group.",
          "",
          "Stuck on why something behaves as it does? Anatomy draws the workings next to a real scroller.",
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
      control: { type: "range", min: 0, max: 100000, step: 500 },
      description: "Length of the generated list.",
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
};

export default meta;

type Story = StoryObj<DemoArgs>;

const render: Story["render"] = (args) => ({
  components: { RVirtualScrollerStory },
  setup: () => ({ args }),
  template: `<RVirtualScrollerStory v-bind="args" />`,
});

/**
 * `topInset` and `bottomInset` stand for chrome over the viewport edges, such
 * as a pinned toolbar or a phone bottom nav. Amber rows are in `viewportRange`
 * but behind that chrome, so `visibleRange` leaves them out.
 */
export const Insets: Story = {
  parameters: usage(
    `<!-- A fixed 56px toolbar covers the top. The rows still scroll under it,
     so reserve room yourself; the insets only correct visibleRange. -->
<RVirtualScroller
  :items="items"
  :get-item-height="48"
  :top-inset="56"
  :bottom-inset="64"
  @update:visible-range="onVisible"
/>`,
  ),
  args: {
    itemCount: 5000,
    overscanLines: 3,
    height: 420,
    topInset: 56,
    bottomInset: 64,
    tint: true,
    stats: true,
  },
  argTypes: only(),
  render,
};

/**
 * The three slots. `#prepend` scrolls away, `#sticky` pins through native
 * CSS sticky, and `#head` sits right above the rows. `innerOffsetTop` in the
 * readout is the space the bands above the rows take.
 */
export const Slots: Story = {
  parameters: usage(
    `<RVirtualScroller :items="items" :get-item-height="48">
  <template #prepend><Hero /></template>   <!-- scrolls away -->
  <template #sticky><Toolbar /></template> <!-- pins once reached -->
  <template #head><ColumnHeads /></template> <!-- just above the rows -->
  <template #default="{ item }"><Row :item="item" /></template>
</RVirtualScroller>`,
  ),
  args: {
    itemCount: 5000,
    overscanLines: 5,
    height: 420,
    showPrepend: true,
    showSticky: true,
    showHead: true,
    stats: true,
  },
  argTypes: only("showPrepend", "showSticky", "showHead"),
  render,
};

/**
 * `scrollToIndex(index, options)` takes the DOM's `scrollIntoView` options
 * (`block`, `inline`, `behavior`) plus `glideMs`, a linear glide. The demo
 * sets the sticky band's height as the scroller's CSS `scroll-padding-top`,
 * so the target row lands just below the pinned toolbar.
 */
export const ScrollToIndex: Story = {
  parameters: usage(
    `const scroller = useTemplateRef("scroller");

// With scroll-padding-top: 48px on the scroller, row 2500 lands just below a
// 48px pinned toolbar; "center" holds it mid-view, glideMs moves linearly.
scroller.value?.scrollToIndex(2500, { block: "center", glideMs: 200 });`,
  ),
  args: {
    itemCount: 5000,
    overscanLines: 5,
    height: 420,
    showPrepend: true,
    showSticky: true,
    stats: true,
    methods: true,
  },
  argTypes: only("itemCount", "showPrepend", "showSticky"),
  render,
};

export const PageScroll: Story = {
  parameters: {
    docs: {
      description: {
        story: [
          "The mode the gallery uses (`pageScroll`): the document scrolls and the list grows to its full height in the page, so there is no scroll box of its own. Fixed chrome, here a top bar and a bottom nav, sits over the viewport edges.",
          "",
          "- `topInset` and `bottomInset` tell the scroller how tall that chrome is, so `visibleRange` leaves out the rows hidden behind it (amber).",
          "- The insets add no room at either end. At the top, row 0 starts under the top bar. Scroll to the end and the last row stays under the bottom nav. Turn on `reserveSpace` to leave `topInset` before the rows and `bottomInset` after them, and both clear the chrome.",
        ].join("\n"),
      },
      // The page scrolls, so it needs an iframe of its own in the docs page.
      story: { inline: false, iframeHeight: 520 },
    },
    layout: "fullscreen",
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
  argTypes: {
    ...only("itemCount", "chrome", "reserveSpace"),
    // The page sets the height.
    height: { table: { disable: true } },
  },
  render,
};

/**
 * A grid: `perLine` cells in each line. Only lines are virtualised, so the
 * readout counts lines and items separately, and the ranges stay in items.
 * Squares and rectangles size themselves from the cell width, which makes the
 * size a number, so there is no offset table. `mainGap` spaces the lines and
 * `crossGap` the cells.
 */
export const Grid: Story = {
  parameters: usage(
    `<!-- 4 cells per line. Each line is 120px tall, so 10,000 items are
     2,500 offsets. The last line stays ragged. -->
<RVirtualScroller
  :items="games"
  :get-item-height="120"
  :per-line="4"
  :main-gap="8"
  :cross-gap="8"
  :height="480"
/>`,
  ),
  args: {
    itemCount: 5000,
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
  argTypes: only("itemCount", "shape", "methods"),
  render,
};

/**
 * `orientation: horizontal` swaps the axes. The scroll offset is `scrollLeft`,
 * lines are columns positioned with `translateX`, and `getItemHeight` is now
 * the item's width. The container's height is the cross axis.
 */
export const Horizontal: Story = {
  parameters: usage(
    `<!-- The size is now a width. The scroller fills its parent's width. -->
<RVirtualScroller
  :items="games"
  orientation="horizontal"
  :get-item-height="160"
  :main-gap="8"
  :height="220"
/>`,
  ),
  args: {
    itemCount: 1000,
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
  argTypes: only("itemCount", "shape", "methods"),
  render,
};

/**
 * Horizontal with the slots and the insets. `#prepend` scrolls away to the
 * left, `#sticky` pins to the left edge, and `#head` sits right before the
 * columns. `topInset` is the left edge here: it is set to the sticky band's
 * width, so the columns sliding under it drop out of `visibleRange` (amber).
 * `bottomInset` is the right edge. Jumping keeps the target clear of the
 * inset, so it lands just right of the sticky band.
 */
export const HorizontalSlotsAndInsets: Story = {
  parameters: { layout: "padded" },
  args: {
    itemCount: 500,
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
  argTypes: only("itemCount", "showPrepend", "showSticky", "showHead"),
  render,
};

/** Every control at once, for trying combinations. */
export const Playground: Story = {
  parameters: { layout: "padded" },
  args: {
    itemCount: 5000,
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
  render,
};
