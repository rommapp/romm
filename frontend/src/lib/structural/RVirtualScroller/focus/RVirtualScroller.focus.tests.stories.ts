import type { StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, waitFor } from "storybook/test";
import * as Demo from "./RVirtualScroller.focus.stories";

const meta: typeof Demo.default = {
  ...Demo.default,
  title: "Structural/RVirtualScroller/Focus/test",
};
export default meta;

type Story = StoryObj<typeof meta>;

const cellIn = (canvas: HTMLElement, index: number) =>
  canvas.querySelector<HTMLElement>(`[data-index="${index}"]`);

const listIn = (canvas: HTMLElement) =>
  canvas.querySelector<HTMLElement>(".r-virtual-scroller")!;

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
  const list = listIn(canvas);
  list.scrollTop = to(list);
  await new Promise((resolve) => requestAnimationFrame(resolve));
}

function inView(list: HTMLElement, cell: HTMLElement) {
  const outer = list.getBoundingClientRect();
  const inner = cell.getBoundingClientRect();
  return inner.top >= outer.top - 1 && inner.bottom <= outer.bottom + 1;
}

const focusSelectionIn = (canvas: HTMLElement) =>
  [...canvas.querySelectorAll("button")].find((b) =>
    b.textContent?.includes("Focus the selection"),
  )!;

async function expectFocusShown(cell: HTMLElement | null) {
  await expect(document.activeElement).toBe(cell);
  await expect(getComputedStyle(cell!).outlineStyle).toBe("solid");
}

export const FocusSurvivesScrolling: Story = {
  ...Demo.FocusSurvivesScrolling,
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
  ...Demo.KeyboardTravel,
  play: async ({ canvasElement }) => {
    const list = listIn(canvasElement);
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
  ...Demo.KeepMounted,
  play: async ({ canvasElement }) => {
    const list = listIn(canvasElement);

    const kept = await mountedCell(canvasElement, 50_000);

    await expect(kept.dataset.kept).toBe("true");
    await expect(inView(list, kept)).toBe(false);
    await expect(cellIn(canvasElement, 49_996)).toBeNull();

    await userEvent.click(focusSelectionIn(canvasElement));

    await waitFor(async () => {
      await expectFocusShown(kept);
      await expect(inView(list, kept)).toBe(true);
    });
  },
};

export const KeepMountedOff: Story = {
  ...Demo.KeepMounted,
  args: { ...Demo.KeepMounted.args, keepSelection: false },
  play: async ({ canvasElement }) => {
    await mountedCell(canvasElement, 0);

    await userEvent.click(focusSelectionIn(canvasElement));

    await expect(cellIn(canvasElement, 50_000)).toBeNull();
    await expect(
      canvasElement.querySelector("[data-selection-note]")?.textContent,
    ).toContain("nothing to focus");
  },
};
