import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { a11yTodoRules } from "@/utils/storyA11y";
import Scroller from "./RVirtualScroller.vue";

interface Row {
  id: number;
  label: string;
  size?: string;
}

type ScrollerProps = Parameters<typeof Scroller<Row>>[0];

const RVirtualScroller = Scroller as never;

const meta: Meta<ScrollerProps> = {
  title: "Structural/RVirtualScroller",
  component: RVirtualScroller,
  // The scroll viewport isn't focusable, so keyboard users can't scroll it.
  parameters: a11yTodoRules("scrollable-region-focusable"),
  argTypes: {
    // An object control would print all 5000 rows into the docs table.
    items: { control: false },
    height: { control: "text" },
  },
};

export default meta;

type Story = StoryObj<ScrollerProps>;

const longList = Array.from({ length: 5000 }, (_, i) => ({
  id: i,
  label: `Row ${i + 1}`,
}));

export const FiveThousandRows: Story = {
  args: {
    items: longList,
    getItemThicknessPx: () => 44,
    overscanTracks: 25,
    height: 480,
  },
  render: (args) => ({
    components: { RVirtualScroller },
    setup: () => ({ args }),
    template: `
      <div style="width: 320px; border: 1px solid var(--r-color-border); border-radius: var(--r-radius-md); background: var(--r-color-bg-elevated)">
        <RVirtualScroller v-bind="args">
          <template #default="{ item, index }">
            <div style="display:flex;align-items:center;padding:0 var(--r-space-3);height:44px;border-bottom:1px solid var(--r-color-border);font-size:var(--r-font-size-sm);">
              <span style="opacity:0.5;width:48px">#{{ index }}</span>
              <span>{{ item.label }}</span>
            </div>
          </template>
        </RVirtualScroller>
      </div>
    `,
  }),
};

/**
 * Prepend + sticky slots: the hero scrolls with the list and the toolbar pins
 * to the top through native CSS sticky.
 */
export const PrependAndStickyToolbar: Story = {
  args: {
    items: longList,
    getItemThicknessPx: () => 44,
    overscanTracks: 25,
    height: 480,
  },
  render: (args) => ({
    components: { RVirtualScroller },
    setup: () => ({ args }),
    template: `
      <div style="width: 360px; border: 1px solid var(--r-color-border); border-radius: var(--r-radius-md); background: var(--r-color-bg-elevated)">
        <RVirtualScroller v-bind="args">
          <template #prepend>
            <div style="padding: var(--r-space-4); background: var(--r-color-bg-subtle); border-bottom: 1px solid var(--r-color-border);">
              <div style="font-weight: var(--r-font-weight-bold); font-size: var(--r-font-size-lg);">Hero</div>
              <div style="opacity: 0.7; font-size: var(--r-font-size-sm)">Scrolls with the list</div>
            </div>
          </template>
          <template #sticky>
            <div style="display:flex;align-items:center;height:48px;padding:0 var(--r-space-3);background: var(--r-color-bg-elevated);border-bottom: 1px solid var(--r-color-border);font-size:var(--r-font-size-sm);font-weight: var(--r-font-weight-semibold);">
              Sticky toolbar (pins on scroll)
            </div>
          </template>
          <template #default="{ item, index }">
            <div style="display:flex;align-items:center;padding:0 var(--r-space-3);height:44px;border-bottom:1px solid var(--r-color-border);font-size:var(--r-font-size-sm);">
              <span style="opacity:0.5;width:48px">#{{ index }}</span>
              <span>{{ item.label }}</span>
            </div>
          </template>
        </RVirtualScroller>
      </div>
    `,
  }),
};

// Variable per-row heights: exercises binary search and exact offsets.
const variableList = Array.from({ length: 1000 }, (_, i) => ({
  id: i,
  label: `Row ${i + 1}`,
  size: i % 5 === 0 ? "tall" : "short",
}));

export const VariableHeights: Story = {
  args: {
    items: variableList,
    getItemThicknessPx: (item) => (item.size === "tall" ? 80 : 32),
    overscanTracks: 12,
    height: 480,
  },
  render: (args) => ({
    components: { RVirtualScroller },
    setup: () => ({ args }),
    template: `
      <div style="width: 320px; border: 1px solid var(--r-color-border); border-radius: var(--r-radius-md); background: var(--r-color-bg-elevated)">
        <RVirtualScroller v-bind="args">
          <template #default="{ item, index }">
            <div :style="{
              display: 'flex',
              alignItems: 'center',
              padding: '0 var(--r-space-3)',
              height: item.size === 'tall' ? '80px' : '32px',
              borderBottom: '1px solid var(--r-color-border)',
              fontSize: 'var(--r-font-size-sm)',
              fontWeight: item.size === 'tall' ? 'var(--r-font-weight-semibold)' : 'normal',
            }">
              <span style="opacity:0.5;width:48px">#{{ index }}</span>
              <span>{{ item.label }} ({{ item.size }})</span>
            </div>
          </template>
        </RVirtualScroller>
      </div>
    `,
  }),
};
