import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerSections from "./RVirtualScrollerSections.story.vue";

type DemoArgs = InstanceType<typeof RVirtualScrollerSections>["$props"];

const meta: Meta<DemoArgs & Record<string, unknown>> = {
  title: "Structural/RVirtualScroller/Sections",
  component: RVirtualScroller,
  parameters: {
    ...a11yTodoRules("scrollable-region-focusable"),
    docs: {
      description: {
        component: [
          "`sections` marks where each header item sits in `items`. Each section becomes a box holding its header line and its body lines, and the header is native `position: sticky` inside that box.",
          "",
          "- The browser pins the header and the next section's box pushes it out. No scroll handler runs.",
          "- A header always gets a line of its own, and the body restarts `perLine` after it, so every section ends in its own ragged line.",
          "- A section's header stays mounted while any of its body is in the window, however far it has scrolled.",
          "- The header pins at `topInset`, and the pinned part counts as covered space in `visibleRange`.",
          "- `update:activeSection` and the exposed `activeSection` name the section under the pinned header.",
          "",
          "Headers need an opaque background. The readout counts what is really mounted.",
        ].join("\n"),
      },
    },
  },
  argTypes: {
    data: {
      control: "radio",
      options: ["alphabet", "platforms", "uneven", "stress"],
      description: "Which buckets the harness builds.",
      table: { category: "Demo" },
    },
    perLine: {
      control: { type: "range", min: 1, max: 8, step: 1 },
      description: "Cells per body line.",
    },
    orientation: { control: "radio", options: ["vertical", "horizontal"] },
    mainGap: { control: { type: "range", min: 0, max: 24, step: 1 } },
    crossGap: { control: { type: "range", min: 0, max: 24, step: 1 } },
    topInset: {
      control: { type: "range", min: 0, max: 120, step: 4 },
      description: "Where headers pin, and what `visibleRange` leaves out.",
    },
    bottomInset: { control: { type: "range", min: 0, max: 120, step: 4 } },
    overscanLines: { control: { type: "range", min: 0, max: 20, step: 1 } },
    height: {
      control: { type: "range", min: 200, max: 700, step: 10 },
      table: { category: "Demo" },
    },
    headSize: {
      control: { type: "range", min: 24, max: 80, step: 2 },
      description: "Header size on the main axis.",
      table: { category: "Demo" },
    },
    cellSize: {
      control: { type: "range", min: 24, max: 120, step: 2 },
      description: "Body line size on the main axis.",
      table: { category: "Demo" },
    },
    readout: { control: "boolean", table: { category: "Demo" } },
    jumps: { control: "boolean", table: { category: "Demo" } },
    insetBar: { control: "boolean", table: { category: "Demo" } },
  },
  render: (args) => ({
    components: { RVirtualScrollerSections },
    setup: () => ({ args }),
    template: `<RVirtualScrollerSections v-bind="args" />`,
  }),
};
export default meta;

type Story = StoryObj<typeof meta>;

export const Basic: Story = {
  args: { data: "alphabet" },
  parameters: {
    docs: {
      source: {
        type: "code",
        language: "html",
        code: `<!-- items holds the headers too. sections says where each one is. -->
<RVirtualScroller
  :items="rows"
  :sections="buckets"
  :get-item-size="(row) => (row.kind === 'head' ? 36 : 44)"
  :height="480"
>
  <template #default="{ item }">
    <SectionHeader v-if="item.kind === 'head'" :label="item.label" />
    <Row v-else :row="item" />
  </template>
</RVirtualScroller>

// rows:    [A, a1, a2, a3, B, b1, b2, ...]
// buckets: [{ start: 0 }, { start: 4 }, ...]`,
      },
    },
  },
};

export const PushOut: Story = {
  args: { data: "alphabet" },
  parameters: {
    docs: {
      description: {
        story:
          "Scroll slowly through a boundary: the next header arrives and carries the pinned one out. The browser does the push, so it is as smooth as native scrolling. `pinnedCover` is how much of the viewport the pinned header still covers, so it shrinks while `visibleRange` grows to match.",
      },
    },
  },
};

export const Grid: Story = {
  args: { data: "alphabet", perLine: 4, mainGap: 8, crossGap: 8, cellSize: 56 },
  parameters: {
    docs: {
      description: {
        story:
          "Each header takes a full line and the body restarts `perLine` after it, so every section ends in its own ragged line.",
      },
    },
  },
};

export const Uneven: Story = {
  args: { data: "uneven", jumps: true },
  parameters: {
    docs: {
      description: {
        story:
          "Sections of 1, 2, 400, 1, 60, 1200 and 3 items. A one-item section still pins and is pushed out; the 1200-item section keeps its header mounted while thousands of pixels of body scroll past.",
      },
    },
  },
};

export const Horizontal: Story = {
  args: {
    data: "platforms",
    orientation: "horizontal",
    cellSize: 72,
    headSize: 48,
  },
  parameters: {
    docs: {
      description: {
        story:
          "The same boxes along the other axis: headers pin to the left edge and are pushed out sideways.",
      },
    },
  },
};

export const Insets: Story = {
  args: {
    data: "platforms",
    topInset: 48,
    insetBar: true,
    bottomInset: 0,
    jumps: true,
  },
  parameters: {
    docs: {
      description: {
        story:
          "Headers pin below the fixed bar, not under it. `visibleRange` leaves out the bar and the pinned header, so its `first` is the first row you can actually read. The jump buttons land a section's header at the pin line, and `scrollToIndex` on a body item lands it just below its header.",
      },
    },
  },
};

export const Stress: Story = {
  args: { data: "stress", overscanLines: 3 },
  parameters: {
    docs: {
      description: {
        story:
          "5,000 sections and about 100,000 items. Scroll anywhere: the readout's DOM counts stay small, and the pinned section stays correct.",
      },
    },
  },
};
