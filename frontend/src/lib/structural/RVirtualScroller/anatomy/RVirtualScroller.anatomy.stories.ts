import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, waitFor } from "storybook/test";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerSections from "../sections/RVirtualScrollerSections.story.vue";
import RVirtualScrollerAnatomy from "./RVirtualScrollerAnatomy.story.vue";

type DemoArgs = InstanceType<typeof RVirtualScrollerAnatomy>["$props"];

const meta: Meta<DemoArgs & Record<string, unknown>> = {
  title: "Structural/RVirtualScroller/Anatomy",
  component: RVirtualScroller,
  parameters: {
    ...a11yTodoRules("scrollable-region-focusable"),
    docs: {
      description: {
        component: [
          "How a virtual scroller fakes a long list, with the workings drawn next to a real one. Read the stories in order:",
          "",
          "1. **The trick.** The scrollbar belongs to an empty `.r-virtual-scroller__inner`. A few rows are real.",
          "2. **The window.** `renderedRange`, `viewportRange`, `visibleRange`, and what `overscanLines` buys.",
          "3. **The offset table.** `lineStarts`: why every size is needed up front, and why a number is free.",
          "4. **The search.** `findFirstLine` and `findLastLine`: how a scroll offset becomes a line.",
          "5. **Jumping.** `scrollToIndex`: how an item index becomes a scroll offset.",
          "6. **Lines and sections.** How `perLine` and `sections` sit on the same machinery.",
          "",
          "Every label in these stories is a name from the code. Where the code lives:",
          "",
          "| Name | File |",
          "| --- | --- |",
          "| `lineStarts`, `lineTop`, `lineEnd`, `totalSize` | `useLineGeometry.ts` |",
          "| `findFirstLine`, `findLastLine` | `search.ts` |",
          "| `scrollTop`, `innerOffsetTop` | `useScrollTracking.ts` |",
          "| `renderedLines`, `renderedRange`, `viewportRange`, `visibleRange`, `activeSection` | `useViewportRanges.ts` |",
          "| `scrollToIndex`, `scrollTo` | `RVirtualScroller.vue` |",
          "| `sections`, `Segment` | `sectionLayout.ts` |",
        ].join("\n"),
      },
    },
  },
  argTypes: {
    itemCount: {
      control: { type: "range", min: 0, max: 100_000, step: 100 },
      description: "How many items the list claims to hold.",
    },
    sizeMode: {
      control: "radio",
      options: ["constant", "function", "uneven"],
      description:
        "`constant` passes a number. `function` passes a callback that returns the same size. `uneven` returns a different size per item.",
    },
    rowSize: { control: { type: "range", min: 24, max: 120, step: 2 } },
    overscanLines: {
      control: { type: "range", min: 0, max: 25, step: 1 },
      description: "Lines mounted beyond each edge of the viewport.",
    },
    height: { control: { type: "range", min: 200, max: 700, step: 10 } },
    topInset: { control: { type: "range", min: 0, max: 120, step: 4 } },
    xray: { control: "boolean" },
    minimap: { control: "boolean" },
    bands: { control: "boolean" },
    churn: { control: "boolean" },
    offsets: { control: "boolean" },
    search: { control: "boolean" },
    jump: { control: "boolean" },
    prependPx: {
      control: { type: "range", min: 0, max: 300, step: 10 },
      description: "A `#prepend` band above the list: raises `innerOffsetTop`.",
    },
    stickyPx: {
      control: { type: "range", min: 0, max: 120, step: 4 },
      description:
        "A pinned `#sticky` band, set as the scroller's CSS `scroll-padding-top`.",
    },
  },
  render: (args) => ({
    components: { RVirtualScrollerAnatomy },
    setup: () => ({ args }),
    template: `<RVirtualScrollerAnatomy v-bind="args" />`,
  }),
};
export default meta;

type Story = StoryObj<typeof meta>;

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));

export const TheTrick: Story = {
  name: "1. The trick",
  args: { itemCount: 10_000, sizeMode: "constant", xray: true, minimap: true },
  parameters: {
    docs: {
      description: {
        story: [
          "The dashed, hatched box is `.r-virtual-scroller__inner`, sized to `totalSize`: one element as tall as the whole list, with no rows in it. The scrollbar measures it, so the thumb behaves as if every row existed.",
          "",
          "Only the rows near the viewport are real. Each line is a `.r-virtual-scroller__item`, placed with `transform: translateY(lineTop)`, and the value is written beside it. Scroll, and lines leave one end while new ones appear at the other, each at the offset it would have had in a full list.",
          "",
          "Drop the X-ray and nothing looks different. That is the point.",
        ].join("\n"),
      },
    },
  },
  play: async ({ canvasElement }) => {
    const scroller = canvasElement.querySelector<HTMLElement>(
      ".r-virtual-scroller",
    )!;
    scroller.scrollTop = 200_000;
    await frame();
    await waitFor(async () => {
      const rows = canvasElement.querySelectorAll("[data-row]").length;
      await expect(rows).toBeGreaterThan(0);
      await expect(rows).toBeLessThan(60);
    });
  },
};

export const TheWindow: Story = {
  name: "2. The window",
  args: {
    itemCount: 2000,
    overscanLines: 4,
    bands: true,
    minimap: true,
    churn: true,
    topInset: 0,
  },
  parameters: {
    docs: {
      description: {
        story: [
          "The darker rows are `viewportRange`. The lighter rows are the rest of `renderedRange`: the items on the `overscanLines`, mounted early so a fast scroll never reveals an empty gap. The bar above and the strip beside the scroller show the same ranges for the whole list, to scale.",
          "",
          "- Raise `overscanLines` and the amber band grows: fewer blank frames, more nodes to keep.",
          "- The churn counter shows the real cost of a scroll step: how many nodes were mounted and removed.",
          "- Add a `topInset` and `visibleRange` stops matching `viewportRange`: rows behind the fixed bar are in the viewport but not visible.",
        ].join("\n"),
      },
    },
  },
};

export const TheOffsetTable: Story = {
  name: "3. The offset table",
  args: {
    itemCount: 100_000,
    sizeMode: "uneven",
    offsets: true,
    minimap: false,
  },
  parameters: {
    docs: {
      description: {
        story: [
          "To place row 60,000 without mounting rows 0 to 59,999, the scroller needs to know where it starts. So `useLineGeometry` calls `getItemSize` for **every item once** and keeps the running totals as `lineStarts`. `lineTop(line)` and `lineEnd(line)` read from it.",
          "",
          "Watch the counters. `getItemSize` runs once per item when the `items` array changes, and **not at all while scrolling**. Press *New items array* to pay the cost again.",
          "",
          "Switch `sizeMode` to `constant` and both counters stay at zero: with a number, `lineStarts` is never built and `lineTop(l)` is just `l * (size + mainGap)`. That is why a number is the fast path.",
        ].join("\n"),
      },
    },
  },
  play: async ({ canvasElement }) => {
    const scroller = canvasElement.querySelector<HTMLElement>(
      ".r-virtual-scroller",
    )!;
    scroller.scrollTop = 500_000;
    await frame();
    await waitFor(async () => {
      const text = canvasElement.querySelector(
        "[data-calls-scroll]",
      )?.textContent;
      await expect(text?.trim()).toBe("0");
    });
  },
};

export const TheSearch: Story = {
  name: "4. The search",
  args: {
    itemCount: 100_000,
    sizeMode: "uneven",
    search: true,
    bands: true,
  },
  parameters: {
    docs: {
      description: {
        story: [
          "A scroll position is a pixel offset. The scroller needs a line. Because `lineStarts` is sorted, `findFirstLine` (in `search.ts`) is a **binary search**: it probes the middle line, throws away the half that cannot hold the answer, and repeats. About 17 probes for 100,000 lines, where a loop would check them all. `findLastLine` does the same for the bottom edge.",
          "",
          "This panel calls those two real functions over the same offsets and lists every probe for the current `scrollTop`. Use the jump buttons and note the step count barely moves. The panel confirms both results equal the `viewportRange` the scroller emitted.",
          "",
          "With a numeric `getItemSize` there is no `lineStarts` to build or read: each probe computes `lineTop(l) = l * (size + mainGap)`. The search itself still runs.",
        ].join("\n"),
      },
    },
  },
  play: async ({ canvasElement }) => {
    const scroller = canvasElement.querySelector<HTMLElement>(
      ".r-virtual-scroller",
    )!;
    scroller.scrollTop = 1_234_567;
    await frame();
    await waitFor(async () => {
      const note = canvasElement.querySelector("[data-match]")?.textContent;
      await expect(note).toContain("Matches");
    });
  },
};

export const Jumping: Story = {
  name: "5. Jumping",
  args: {
    itemCount: 100_000,
    sizeMode: "uneven",
    jump: true,
    prependPx: 120,
    stickyPx: 48,
    bands: true,
  },
  parameters: {
    docs: {
      description: {
        story: [
          "`scrollToIndex(index)` never scrolls through the rows in between, and it never measures anything. It is a lookup and a subtraction:",
          "",
          "1. `lineOfItem(index)` finds the line holding the item. With `perLine` 1 that is the index itself.",
          "2. `lineTop(line)` reads where that line starts from `lineStarts`.",
          "3. `+ innerOffsetTop`: the list does not start at the top of the scroll content when a `#prepend` band sits above it.",
          "4. `- padding`: leave room for the larger of `topInset` and the scroller's CSS `scroll-padding-top` (here the pinned `#sticky` band), so the row lands below it instead of behind it.",
          "5. `scrollTo(target)` writes `scrollTop` once. The scroll event then runs `findFirstLine` and `findLastLine`, the rows around the target mount, and the jump is done.",
          "",
          "The table on the right fills in each term for the index you pick, and then measures where the row's top edge really landed. It should equal `stickyPx`.",
          "",
          "Try it: raise `prependPx` and watch `innerOffsetTop` and the target move together. Tick *smooth* and a long jump still goes straight there: past three viewports the scroller skips the animation, because animating would mount every row on the way.",
          "",
          "With `sections`, a body item also subtracts its section's header height, so it lands below the pinned header. That is shown under Sections.",
        ].join("\n"),
      },
    },
  },
  play: async ({ canvasElement }) => {
    const input = canvasElement.querySelector<HTMLInputElement>(
      'input[type="number"]',
    )!;
    input.value = "60000";
    input.dispatchEvent(new Event("input"));
    const go = [...canvasElement.querySelectorAll("button")].find((b) =>
      b.textContent?.includes("scrollToIndex("),
    )!;
    go.click();
    await waitFor(async () => {
      const landed = canvasElement.querySelector("[data-jump-landed]");
      await expect(Number(landed?.textContent)).toBeCloseTo(48, 0);
    });
  },
};

// The sections harness takes these, not the anatomy one the meta types.
const sectionArgs = {
  data: "alphabet",
  perLine: 3,
  mainGap: 8,
  crossGap: 8,
  cellSize: 56,
  xray: true,
  topInset: 0,
};

export const LinesAndSections: Story = {
  name: "6. Lines and sections",
  args: sectionArgs,
  argTypes: {
    // The harness for this story is the sections one, with its own controls.
    itemCount: { table: { disable: true } },
    sizeMode: { table: { disable: true } },
    rowSize: { table: { disable: true } },
    minimap: { table: { disable: true } },
    bands: { table: { disable: true } },
    churn: { table: { disable: true } },
    offsets: { table: { disable: true } },
    search: { table: { disable: true } },
  },
  render: (args) => ({
    components: { RVirtualScrollerSections },
    setup: () => ({ args }),
    template: `<RVirtualScrollerSections v-bind="args" />`,
  }),
  parameters: {
    docs: {
      description: {
        story: [
          "Everything above still holds, with one change: the scroller virtualises **lines**, not items. A line is `perLine` cells side by side, so 10 rows of 3 is 10 offsets, not 30.",
          "",
          "With `sections`, the lines of each section share a **box** (dashed). Its header is `position: sticky` inside it. A sticky element can't leave its container, so when the next box slides up, the header is carried out with the box it belongs to. The browser does it, with no scroll handler.",
          "",
          "The box's `top` and `height` come straight from the offset table.",
        ].join("\n"),
      },
    },
  },
};
