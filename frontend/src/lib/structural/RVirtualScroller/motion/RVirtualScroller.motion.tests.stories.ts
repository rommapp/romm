import type { StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, waitFor, within } from "storybook/test";
import * as Demo from "./RVirtualScroller.motion.stories";

const meta: typeof Demo.default = {
  ...Demo.default,
  title: "Structural/RVirtualScroller/Motion/test",
};
export default meta;

type Story = StoryObj<typeof meta>;

async function linesMountedByMove(canvasElement: HTMLElement) {
  const canvas = within(canvasElement);

  await userEvent.click(
    canvas.getByRole("button", { name: "Go to the last item" }),
  );

  let lines = 0;
  await waitFor(
    async () => {
      const cell = canvasElement.querySelector("[data-run] [data-lines]");
      await expect(cell).toBeTruthy();
      lines = Number(cell!.textContent!.replace(/,/g, ""));
    },
    { timeout: 8000 },
  );
  return lines;
}

export const AnimatesTheWholeWay: Story = {
  ...Demo.LongMove,
  args: { ...Demo.LongMove.args, glideMs: 600, jumpAhead: "off" },
  play: async ({ canvasElement }) => {
    const lines = await linesMountedByMove(canvasElement);

    await expect(lines).toBeGreaterThan(200);
  },
};

export const JumpBeyondSkipsTheTrip: Story = {
  ...Demo.LongMove,
  args: { ...Demo.LongMove.args, glideMs: 600, jumpAhead: "1 screen" },
  play: async ({ canvasElement }) => {
    const lines = await linesMountedByMove(canvasElement);

    await expect(lines).toBeLessThan(60);
  },
};
