import type { StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, waitFor, within } from "storybook/test";
import * as Demo from "./RVirtualScroller.sections.stories";

const meta: typeof Demo.default = {
  ...Demo.default,
  title: "Structural/RVirtualScroller/Sections/test",
};
export default meta;

type Story = StoryObj<typeof meta>;

// The headers' and scroller's edges, read off the DOM after a scroll.
async function scrolledTo(
  canvas: HTMLElement,
  offset: number,
  axis: "top" | "left",
) {
  const scroller = canvas.querySelector<HTMLElement>(".r-virtual-scroller")!;
  if (axis === "top") scroller.scrollTop = offset;
  else scroller.scrollLeft = offset;
  await new Promise((resolve) => requestAnimationFrame(resolve));
  const edge = (el: Element) => el.getBoundingClientRect()[axis];
  const header = (label: string) =>
    [...canvas.querySelectorAll("[data-head]")].find(
      (el) => el.querySelector("strong")?.textContent === label,
    );
  return { scroller, edge, header };
}

// A: 3 rows, B: 12, ... at 36px headers and 44px rows. A spans 0 to 168 and B
// 168 to 732.
export const Basic: Story = {
  ...Demo.Basic,
  play: async ({ canvasElement }) => {
    const { scroller, edge, header } = await scrolledTo(
      canvasElement,
      400,
      "top",
    );
    await waitFor(async () => {
      const pinned = header("B");
      await expect(pinned).toBeTruthy();
      await expect(
        Math.abs(edge(pinned!) - edge(scroller)),
      ).toBeLessThanOrEqual(1);
    });
  },
};

export const PushOut: Story = {
  ...Demo.PushOut,
  play: async ({ canvasElement }) => {
    // 18px before A's box ends: A's 36px header is half pushed out.
    const { scroller, edge, header } = await scrolledTo(
      canvasElement,
      150,
      "top",
    );
    await waitFor(async () => {
      const pushed = header("A");
      await expect(pushed).toBeTruthy();
      await expect(edge(pushed!) - edge(scroller)).toBeCloseTo(-18, 0);
      const cover = [...canvasElement.querySelectorAll("dt")].find(
        (dt) => dt.textContent === "pinnedCover",
      )?.nextElementSibling;
      await expect(cover?.textContent).toBe("18 px");
    });
  },
};

export const Horizontal: Story = {
  ...Demo.Horizontal,
  play: async ({ canvasElement }) => {
    const { scroller, edge, header } = await scrolledTo(
      canvasElement,
      // Past the first section (48 + 6 * 72 = 480), inside the second.
      700,
      "left",
    );
    await waitFor(async () => {
      const pinned = header("Blip Station");
      await expect(pinned).toBeTruthy();
      await expect(
        Math.abs(edge(pinned!) - edge(scroller)),
      ).toBeLessThanOrEqual(1);
    });
  },
};

export const Insets: Story = {
  ...Demo.Insets,
  play: async ({ canvasElement }) => {
    const { scroller, edge, header } = await scrolledTo(
      canvasElement,
      400,
      "top",
    );
    await waitFor(async () => {
      // The first section is 36 + 6 * 44 = 300px, so 400 is inside the second.
      const pinned = header("Blip Station");
      await expect(pinned).toBeTruthy();
      await expect(edge(pinned!) - edge(scroller)).toBeCloseTo(48, 0);
    });
  },
};

async function expectPinnedAtTop(canvas: HTMLElement, label: string) {
  const scroller = canvas.querySelector<HTMLElement>(".r-virtual-scroller")!;
  await waitFor(async () => {
    const header = [...canvas.querySelectorAll("[data-head]")].find(
      (el) => el.querySelector("strong")?.textContent === label,
    );
    await expect(header).toBeTruthy();
    await expect(
      Math.abs(
        header!.getBoundingClientRect().top -
          scroller.getBoundingClientRect().top,
      ),
    ).toBeLessThanOrEqual(1);
  });
}

// Platforms: Aurora 64 holds 6 rows and Blip Station 43, so Cobalt Handheld's
// header starts at 300 + 36 + 43 * 44 = 2228px.
export const Skip: Story = {
  ...Demo.Skip,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const scroller = canvasElement.querySelector<HTMLElement>(
      ".r-virtual-scroller",
    )!;

    await userEvent.click(canvas.getByRole("button", { name: "Next section" }));
    await userEvent.click(canvas.getByRole("button", { name: "Next section" }));

    await expectPinnedAtTop(canvasElement, "Cobalt Handheld");

    scroller.dispatchEvent(new WheelEvent("wheel"));
    scroller.scrollTop = 2228 + 200;
    const back = await canvas.findByRole("button", {
      name: "Back to the start",
    });
    await userEvent.click(back);

    await expectPinnedAtTop(canvasElement, "Cobalt Handheld");

    await userEvent.click(
      canvas.getByRole("button", { name: "Previous section" }),
    );

    await expectPinnedAtTop(canvasElement, "Blip Station");
  },
};

export const SkipFromHeaders: Story = {
  ...Demo.Skip,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    await userEvent.click(
      canvas.getByRole("button", { name: "Skip to Blip Station" }),
    );

    await expectPinnedAtTop(canvasElement, "Blip Station");
    const handed = canvas.getByRole("button", {
      name: "Skip to Cobalt Handheld",
    });
    await waitFor(async () => {
      await expect(document.activeElement).toBe(handed);
      await expect(getComputedStyle(handed).outlineStyle).toBe("solid");
    });

    await userEvent.keyboard("{Enter}");

    await expectPinnedAtTop(canvasElement, "Cobalt Handheld");
    await waitFor(async () => {
      await expect(document.activeElement?.getAttribute("aria-label")).toBe(
        "Skip to Dune Arcade",
      );
    });
    await expect(
      canvasElement.querySelector("[aria-current='true']")?.textContent?.trim(),
    ).toBe("3");
  },
};

export const SoftSkips: Story = {
  ...Demo.Skip,
  play: async ({ canvasElement }) => {
    const panel = within(
      canvasElement.querySelector<HTMLElement>(
        "[aria-label='Section transport']",
      )!,
    );
    const scroller = canvasElement.querySelector<HTMLElement>(
      ".r-virtual-scroller",
    )!;

    await userEvent.click(
      panel.getByRole("button", { name: "Forward one screen" }),
    );

    await waitFor(async () => {
      await expect(scroller.scrollTop).toBeGreaterThan(
        scroller.clientHeight / 2,
      );
    });

    await userEvent.click(
      panel.getByRole("button", { name: "Back one screen" }),
    );

    await waitFor(async () => {
      await expect(scroller.scrollTop).toBeLessThan(scroller.clientHeight / 2);
    });
  },
};

export const Stress: Story = {
  ...Demo.Stress,
  play: async ({ canvasElement }) => {
    await scrolledTo(canvasElement, 400_000, "top");
    await waitFor(async () => {
      await expect(
        canvasElement.querySelectorAll(".r-virtual-scroller__section").length,
      ).toBeLessThan(40);
    });
  },
};
