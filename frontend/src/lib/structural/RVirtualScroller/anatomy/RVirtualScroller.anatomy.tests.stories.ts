import type { StoryObj } from "@storybook/vue3-vite";
import { expect, waitFor } from "storybook/test";
import * as Demo from "./RVirtualScroller.anatomy.stories";

const meta: typeof Demo.default = {
  ...Demo.default,
  title: "Structural/RVirtualScroller/Anatomy/test",
};
export default meta;

type Story = StoryObj<typeof meta>;

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));

const scrollerIn = (canvas: HTMLElement) =>
  canvas.querySelector<HTMLElement>(".r-virtual-scroller")!;

export const TheTrick: Story = {
  ...Demo.TheTrick,
  play: async ({ canvasElement }) => {
    scrollerIn(canvasElement).scrollTop = 200_000;
    await frame();
    await waitFor(async () => {
      const rows = canvasElement.querySelectorAll("[data-row]").length;
      await expect(rows).toBeGreaterThan(0);
      await expect(rows).toBeLessThan(60);
    });
  },
};

export const TheOffsetTable: Story = {
  ...Demo.TheOffsetTable,
  play: async ({ canvasElement }) => {
    scrollerIn(canvasElement).scrollTop = 500_000;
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
  ...Demo.TheSearch,
  play: async ({ canvasElement }) => {
    scrollerIn(canvasElement).scrollTop = 1_234_567;
    await frame();
    await waitFor(async () => {
      const note = canvasElement.querySelector("[data-match]")?.textContent;
      await expect(note).toContain("Matches");
    });
  },
};

export const Jumping: Story = {
  ...Demo.Jumping,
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
