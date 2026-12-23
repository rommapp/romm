import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, within } from "storybook/test";
import { ref } from "vue";
import ThemeAccentPicker from "./ThemeAccentPicker.vue";

const meta: Meta<typeof ThemeAccentPicker> = {
  title: "Settings/ThemeAccentPicker",
  component: ThemeAccentPicker,
};

export default meta;

type Story = StoryObj<typeof ThemeAccentPicker>;

export const Presets: Story = {
  render: () => ({
    components: { ThemeAccentPicker },
    setup: () => ({ accent: ref("") }),
    template: `<ThemeAccentPicker v-model="accent" />`,
  }),
  play: async ({ canvasElement }) => {
    const teal = within(canvasElement).getByRole("button", { name: "Teal" });
    await userEvent.click(teal);
    await expect(teal).toHaveAttribute("aria-pressed", "true");
  },
};
