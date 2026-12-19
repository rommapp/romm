import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, waitFor } from "storybook/test";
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

const cellIn = (canvas: HTMLElement, index: number) =>
  canvas.querySelector<HTMLElement>(`[data-index="${index}"]`);

async function mountedCell(canvas: HTMLElement, index: number) {
  await waitFor(async () => {
    await expect(cellIn(canvas, index)).toBeTruthy();
  });
  return cellIn(canvas, index)!;
}

async function scrollList(
  canvas: HTMLElement,
  to: (list: HTMLElement) => number,
) {
  const list = canvas.querySelector<HTMLElement>(".r-virtual-scroller")!;
  list.scrollTop = to(list);
  await new Promise((resolve) => requestAnimationFrame(resolve));
  return list;
}

function inView(list: HTMLElement, cell: HTMLElement) {
  const outer = list.getBoundingClientRect();
  const inner = cell.getBoundingClientRect();
  return inner.top >= outer.top - 1 && inner.bottom <= outer.bottom + 1;
}

async function expectFocusShown(cell: HTMLElement | null) {
  await expect(document.activeElement).toBe(cell);
  await expect(getComputedStyle(cell!).outlineStyle).toBe("solid");
}

export const Playground: Story = {
  args: { count: 100_000 },
};

export const FocusSurvivesScrolling: Story = {
  args: { count: 100_000, perLine: 4, overscanLines: 2 },
  parameters: {
    docs: {
      description: {
        story:
          "Item 6 is focused, then the list scrolls half a list away and back. Its line is kept the whole time, so the element is never torn down: same node, still focused.",
      },
    },
  },
  play: async ({ canvasElement }) => {
    const focused = await mountedCell(canvasElement, 6);
    focused.focus();

    await scrollList(canvasElement, (list) => list.scrollHeight / 2);

    await waitFor(async () => {
      await expect(cellIn(canvasElement, 10)).toBeNull();
      await expect(cellIn(canvasElement, 6)).toBe(focused);
      await expectFocusShown(focused);
    });

    await scrollList(canvasElement, () => 0);

    await waitFor(async () => {
      await expect(cellIn(canvasElement, 6)).toBe(focused);
      await expectFocusShown(focused);
    });
  },
};

export const KeyboardTravel: Story = {
  args: { count: 100_000, perLine: 4 },
  parameters: {
    docs: {
      description: {
        story:
          "Real focus moves from cell to cell. Arrows step an item or a line, PageUp and PageDown a screen, Home and End the ends of 100,000 items. Each move keeps the target's line mounted first, then focuses it.",
      },
    },
  },
  play: async ({ canvasElement }) => {
    const list = canvasElement.querySelector<HTMLElement>(
      ".r-virtual-scroller",
    )!;
    await userEvent.click(await mountedCell(canvasElement, 0));

    await userEvent.keyboard("{ArrowDown>30/}");

    await waitFor(async () => {
      await expectFocusShown(cellIn(canvasElement, 120));
      await expect(inView(list, cellIn(canvasElement, 120)!)).toBe(true);
    });

    await userEvent.keyboard("{End}");

    await waitFor(async () => {
      await expectFocusShown(cellIn(canvasElement, 99_999));
      await expect(inView(list, cellIn(canvasElement, 99_999)!)).toBe(true);
    });

    await userEvent.keyboard("{Home}");

    await waitFor(async () => {
      await expectFocusShown(cellIn(canvasElement, 0));
    });
  },
};

export const KeepMounted: Story = {
  args: { count: 100_000, perLine: 4, keepMounted: 50_000 },
  parameters: {
    docs: {
      description: {
        story:
          "`keepMounted` is 50,000, far below the window. Its line is in the DOM, tinted, ready to take focus, while the window holds only what is near the top.",
      },
    },
  },
  play: async ({ canvasElement }) => {
    const list = canvasElement.querySelector<HTMLElement>(
      ".r-virtual-scroller",
    )!;

    const kept = await mountedCell(canvasElement, 50_000);

    await expect(kept.dataset.kept).toBe("true");
    await expect(inView(list, kept)).toBe(false);
    await expect(cellIn(canvasElement, 49_996)).toBeNull();
  },
};
