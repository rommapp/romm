import {
  createVNode,
  Fragment,
  type FunctionalComponent,
  h,
  type VNode,
  type VNodeProps,
} from "vue";
import type { RenderedLine } from "./types";

export const VIRTUAL_SCROLLER_LINE_ATTRIBUTE = "data-virtual-line";

interface LineProps {
  line: RenderedLine;
  vertical: boolean;
  perLine: number;
  crossGap: number;
  /** Set on a section header: it sticks this many pixels from the viewport's
   *  start edge, in its box's flow, instead of being positioned. */
  pinAt?: number | undefined;
  attrs?: Record<string, string | number | boolean | undefined> | undefined;
}

interface LineSlots {
  default(props: { item: unknown; index: number }): VNode[];
}

function pinnedStyle({ line, vertical, pinAt }: LineProps) {
  return vertical
    ? { height: `${line.size}px`, top: `${pinAt}px` }
    : { width: `${line.size}px`, height: "100%", left: `${pinAt}px` };
}

function positionedStyle({ line, vertical, perLine, crossGap }: LineProps) {
  const style: Record<string, string> = {
    transform: `translate${vertical ? "Y" : "X"}(${line.top}px)`,
  };
  if (!vertical) style.width = `${line.size}px`;
  else if (perLine > 1) style.height = `${line.size}px`;
  if (perLine > 1) {
    style.gap = `${crossGap}px`;
    style["--r-virtual-scroller-cell"] =
      `calc((100% - ${(perLine - 1) * crossGap}px) / ${perLine})`;
  }
  return style;
}

// Perf: functional, so a line that scrolls in allocates no component instance.
const RVirtualScrollerLine: FunctionalComponent<
  LineProps & VNodeProps,
  Record<string, never>,
  LineSlots
> = (props, { slots }) => {
  const pinned = props.pinAt !== undefined;
  const grid = !pinned && props.perLine > 1;
  const cells = props.line.cells.map(({ key, item, index }) => {
    const content = slots.default?.({ item, index });
    return grid
      ? h("div", { key, class: "r-virtual-scroller__cell" }, content)
      : createVNode(Fragment, { key }, content);
  });
  return h(
    "div",
    {
      ...props.attrs,
      [VIRTUAL_SCROLLER_LINE_ATTRIBUTE]: props.line.line,
      class: [
        props.attrs?.class,
        "r-virtual-scroller__item",
        {
          "r-virtual-scroller__item--pinned": pinned,
          "r-virtual-scroller__item--horizontal": !props.vertical && !pinned,
          "r-virtual-scroller__item--grid": grid,
        },
      ],
      style: [
        props.attrs?.style,
        pinned ? pinnedStyle(props) : positionedStyle(props),
      ],
    },
    cells,
  );
};

RVirtualScrollerLine.props = [
  "line",
  "vertical",
  "perLine",
  "crossGap",
  "pinAt",
  "attrs",
];

export default RVirtualScrollerLine;
