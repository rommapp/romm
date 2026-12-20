import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import RVirtualScroller from "../RVirtualScroller.vue";
import RVirtualScrollerIntro, {
  introduce,
  type StoryIntro,
} from "../RVirtualScrollerIntro.story.vue";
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
          "- The header line is a CSS `scroll-state` container. Style a pinned header with `@container scroll-state(stuck: top)`, no JS needed. Here a pinned header casts a shadow.",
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
    transport: { control: "boolean", table: { category: "Demo" } },
  },
  render: (args, { parameters }) => ({
    components: { RVirtualScrollerSections, RVirtualScrollerIntro },
    setup: () => ({ args, intro: parameters.intro as StoryIntro | undefined }),
    template: `<RVirtualScrollerIntro :intro="intro">
      <RVirtualScrollerSections v-bind="args" />
    </RVirtualScrollerIntro>`,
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

export const Skip: Story = {
  args: {
    data: "platforms",
    transport: true,
    readout: true,
  },
  argTypes: {
    data: {
      control: "radio",
      options: ["platforms", "alphabet", "uneven"],
    },
  },
  parameters: {
    controls: { include: ["data", "perLine", "topInset"] },
    ...introduce({
      topic:
        "Skip from section to section three ways, and see what each one does to the trip.",
      juice:
        "Search results group into sections, such as by platform or by letter. Every button goes to a section in one `scrollToIndex` call, whether it holds 1 game or 1,200. They differ only in how they get there. Cut, the outermost pair, swaps the view in one frame. Travel, the innermost pair, scrolls through every row between, so the distance on the scrollbar is the distance you see. Approach, the pair between them, cuts to one screen short, then scrolls in: the cost of a short trip on any trip, but going back it lands inside the section, so its header swaps in the cut. The readout's amber ticks mark every position the last skip passed: a cut leaves two, a travel leaves a solid run, an approach leaves a gap and a short run. Below them, the count of rows mounted on the way is the bill. Going back works like a CD player: partway into a section it returns to that section's start, and at the start it goes to the section before. Focus moves with the skip to the same button in the header you land under, held by `keepMounted`.",
      tryIt:
        "Jump to section 4 on the panel, then try each of the three forward buttons from there and compare the ticks and the rows mounted. Then go back with each. Hold Enter on a header button: focus walks down the sections. Platforms run from 1 item to 100, so some trips are short hops and some cross several screens. Set `data` to uneven and travel 1,200 items in one press.",
      code: `// The section the transport is on: the one it skipped to, until the user
// scrolls by hand, then the one under the pinned header.
const current = computed(() => heading.value ?? activeSection.value);

// At the start means no further in than the section's first row of items.
const position = visibleRange.value.first - sections[current.value].start;
const atStart = heading.value !== null || position <= perLine;

// Back on the section you are in restarts it. Anywhere else it goes back one.
const previousOf = (section) =>
  section === current.value && !atStart ? section : section - 1;

// Same destination, three ways to get there.
const SKIP_MOTIONS = {
  cut: { behavior: "instant" },
  approach: { behavior: "smooth", jumpBeyond: 1 },
  travel: { behavior: "smooth" },
};

function seek(section, motion) {
  heading.value = section;                 // :keep-mounted="sections[heading].start"
  scroller.value?.scrollToIndex(sections[section].start, SKIP_MOTIONS[motion]);
}

// A header's own buttons: skip, then hand focus to the same button there.
async function skipFrom(section, skip) {
  const target = skip.back ? previousOf(section) : section + 1;
  seek(target, skip.motion);
  await nextTick();
  focusFromInput(skipButton(target, skip), { preventScroll: true });
}`,
    }),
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
