import type { Meta, StoryObj } from "@storybook/vue3-vite";
import RButton from "../RButton/RButton.vue";
import REmptyState from "./REmptyState.vue";

const meta: Meta<typeof REmptyState> = {
  title: "Primitives/REmptyState",
  component: REmptyState,
  argTypes: {
    iconSize: { control: "text" },
    size: {
      control: "select",
      options: ["x-small", "small", "default", "large", "x-large"],
    },
    variant: { control: "inline-radio", options: ["boxed", "plain"] },
  },
  render: (args) => ({
    components: { REmptyState },
    setup: () => ({ args }),
    template: `<REmptyState v-bind="args" />`,
  }),
};

export default meta;
type Story = StoryObj<typeof REmptyState>;

export const Default: Story = {
  args: {
    icon: "mdi-tray-remove",
    title: "Nothing here yet",
    hint: "Once you add something it will show up in this list.",
  },
};

export const Compact: Story = {
  args: {
    size: "small",
    icon: "mdi-music-note-outline",
    title: "No tracks",
  },
};

/** Inside a surface that already frames it, like a table body. */
export const Plain: Story = {
  args: {
    variant: "plain",
    size: "small",
    icon: "mdi-folder-search-outline",
    iconSize: 32,
    title: "No results",
  },
};

export const WithActions: Story = {
  args: {
    icon: "mdi-book-open-page-variant-outline",
    title: "No manual yet",
    hint: "Upload a PDF or re-download from the metadata source.",
  },
  render: (args) => ({
    components: { REmptyState, RButton },
    setup: () => ({ args }),
    template: `
      <REmptyState v-bind="args">
        <template #actions>
          <RButton prepend-icon="mdi-cloud-upload-outline">Upload</RButton>
          <RButton variant="outlined" prepend-icon="mdi-cloud-download-outline">Re-download</RButton>
        </template>
      </REmptyState>
    `,
  }),
};

export const WithCorner: Story = {
  args: { icon: "mdi-bell-check-outline", title: "No notifications" },
  render: (args) => ({
    components: { REmptyState, RButton },
    setup: () => ({ args }),
    template: `
      <REmptyState v-bind="args">
        <template #corner>
          <RButton variant="text" size="x-small" icon="mdi-help-circle-outline" aria-label="Help" />
        </template>
      </REmptyState>
    `,
  }),
};
