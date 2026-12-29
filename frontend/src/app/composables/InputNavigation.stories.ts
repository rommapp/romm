import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, within } from "storybook/test";
import { ref } from "vue";
import { useGridNav } from "@/app/composables/useGridNav";
import { useSpatialNav } from "@/app/composables/useSpatialNav";
import RButton from "@/lib/ui/primitives/RButton/RButton.vue";

// Pick an input in the toolbar: "Keyboard" / "Gamepad" show the focus rings;
// "Gamepad" and "Live" drive the grid from a connected controller (D-pad moves, A clicks).
// Up from the first row leaves the grid for the toolbar, as it reaches the top bar in the app.

const TITLES = [
  "Super Metroid",
  "Chrono Trigger",
  "Final Fantasy VI",
  "EarthBound",
  "Mega Man X",
  "Castlevania",
  "Secret of Mana",
  "F-Zero",
  "Star Fox",
] as const;

const meta: Meta = {
  title: "Input Navigation",
  parameters: { layout: "padded" },
  render: () => ({
    components: { RButton },
    setup() {
      const gridRoot = ref<HTMLElement | null>(null);
      const lastPicked = ref<string | null>(null);
      useGridNav(gridRoot, { cellSelector: ".input-nav-cell" });
      useSpatialNav().install();
      return { gridRoot, lastPicked, TITLES };
    },
    template: `
      <div style="display: grid; gap: 16px; max-width: 560px">
        <div style="display: flex; gap: 8px">
          <RButton variant="text" @click="lastPicked = 'Home'">Home</RButton>
          <RButton variant="text" @click="lastPicked = 'Search'">Search</RButton>
        </div>
        <div
          ref="gridRoot"
          style="display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 12px"
        >
          <RButton
            v-for="title in TITLES"
            :key="title"
            class="input-nav-cell"
            variant="translucent"
            @click="lastPicked = title"
          >
            {{ title }}
          </RButton>
        </div>
        <p data-testid="last-picked" style="margin: 0; color: var(--r-color-fg-muted)">
          Picked: {{ lastPicked ?? "nothing yet" }}
        </p>
      </div>
    `,
  }),
};

export default meta;

type Story = StoryObj;

export const WrapGrid: Story = {};

export const KeyboardNavigation: Story = {
  globals: { input: "key" },
  play: async ({ canvasElement }) => {
    await expect(document.documentElement.dataset.input).toBe("key");
    const canvas = within(canvasElement);
    const first = canvas.getByRole("button", { name: TITLES[0] });
    first.focus();
    await userEvent.keyboard("{ArrowRight}");
    await expect(canvas.getByRole("button", { name: TITLES[1] })).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await expect(canvas.getByTestId("last-picked")).toHaveTextContent(
      TITLES[1],
    );
  },
};
