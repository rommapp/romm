import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import { padLayout } from "@/islands/netplay/pads";
import TouchPad from "./TouchPad.vue";

const meta: Meta<typeof TouchPad> = {
  title: "Netplay/TouchPad",
  component: TouchPad,
  args: { onChange: fn() },
};

export default meta;
type Story = StoryObj<typeof TouchPad>;

export const TwoButtons: Story = {
  args: { layout: padLayout("fceumm") },
  play: async ({ args, canvasElement }) => {
    const target = within(canvasElement).getByRole("button", { name: "A" });
    const user = userEvent.setup();
    await user.pointer({ keys: "[TouchA>]", target });
    await expect(args.onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ buttons: 1 << 8 }),
    );
    await user.pointer({ keys: "[/TouchA]", target });
    await expect(args.onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ buttons: 0 }),
    );
  },
};

export const SixButtonsAndShoulders: Story = {
  args: { layout: padLayout("snes9x") },
};

export const Analog: Story = {
  args: { layout: padLayout("mupen64plus_next") },
};
