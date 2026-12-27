import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { RButton } from "@/lib";
import StageNotice from "./StageNotice.vue";

const meta: Meta<typeof StageNotice> = {
  title: "Netplay/StageNotice",
  component: StageNotice,
  decorators: [
    () => ({
      template: `<div style="position: relative; height: 320px"><story /></div>`,
    }),
  ],
};

export default meta;
type Story = StoryObj<typeof StageNotice>;

export const Busy: Story = {
  args: { title: "Lining the games up again", busy: true },
};

export const WithActions: Story = {
  args: {
    title: "Bo left the game",
    hint: "Someone else can take the seat, or the rest can play on.",
  },
  render: (args) => ({
    components: { StageNotice, RButton },
    setup: () => ({ args }),
    template: `
      <StageNotice v-bind="args">
        <template #actions>
          <RButton variant="flat" color="primary">Play on without them</RButton>
          <RButton variant="outlined">Leave the game</RButton>
        </template>
      </StageNotice>
    `,
  }),
};
