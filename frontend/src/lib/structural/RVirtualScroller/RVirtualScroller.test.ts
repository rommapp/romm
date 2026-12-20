import { mount } from "@vue/test-utils";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { h, nextTick, reactive, ref } from "vue";
import { stubResizeObserver } from "@/test-utils/resizeObserver";
import RVirtualScroller from "./RVirtualScroller.vue";

const ROW_H = 100;
const VIEWPORT_H = 500;

// happy-dom lays nothing out, so the scroller would measure a 0-high viewport
// and render no rows at all.
const clientHeight = Object.getOwnPropertyDescriptor(
  HTMLElement.prototype,
  "clientHeight",
);
beforeAll(() => {
  Object.defineProperty(HTMLElement.prototype, "clientHeight", {
    configurable: true,
    get: () => VIEWPORT_H,
  });
});
afterAll(() => {
  if (clientHeight) {
    Object.defineProperty(HTMLElement.prototype, "clientHeight", clientHeight);
  }
});
const reducedMotion = vi.hoisted(() => ({ value: false }));
vi.mock("@/composables/useReducedMotion", () => ({
  useReducedMotion: () => ({ enabled: reducedMotion }),
}));

const items = Array.from({ length: 5 }, (_, id) => ({ id }));

async function mountScroller(offsetShift?: { fromIndex: number; px: number }) {
  const wrapper = mount(RVirtualScroller, {
    attachTo: document.body,
    props: {
      items,
      getItemHeight: () => ROW_H,
      height: VIEWPORT_H,
      offsetShift,
    },
    slots: { default: `<div class="row" />` },
  });
  // The viewport is measured on mount, so the first render has no rows yet.
  await nextTick();
  return wrapper;
}

type Scroller = Awaited<ReturnType<typeof mountScroller>>;

/** Each rendered row's y, read off the transform the scroller writes. */
function tops(wrapper: Scroller): number[] {
  return wrapper.findAll(".r-virtual-scroller__item").map((el) => {
    const match = /translateY\((-?[\d.]+)px\)/.exec(
      el.attributes("style") ?? "",
    );
    return Number(match?.[1]);
  });
}

function innerHeight(wrapper: Scroller): number {
  const style = wrapper.get(".r-virtual-scroller__inner").attributes("style");
  return Number(/height:\s*(-?[\d.]+)px/.exec(style ?? "")?.[1]);
}

describe("RVirtualScroller offsetShift", () => {
  it("stacks the rows on their own heights without one", async () => {
    const wrapper = await mountScroller();

    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400]);
    expect(innerHeight(wrapper)).toBe(500);
    wrapper.unmount();
  });

  // A row animating towards a height the table already reserves: everything
  // after it is pulled back by what it has yet to paint, and the content
  // shrinks to match, so nothing below the row jumps when it settles.
  it("pulls back only the rows after `fromIndex`", async () => {
    const wrapper = await mountScroller({ fromIndex: 1, px: -40 });

    expect(tops(wrapper)).toEqual([0, 100, 160, 260, 360]);
    expect(innerHeight(wrapper)).toBe(460);
    wrapper.unmount();
  });

  it("leaves the rows alone once the shift is back to zero", async () => {
    const wrapper = await mountScroller({ fromIndex: 1, px: 0 });

    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400]);
    expect(innerHeight(wrapper)).toBe(500);
    wrapper.unmount();
  });
});

describe("RVirtualScroller body", () => {
  it("wraps the head and the rows, but not the prepend, in bodyAttrs", async () => {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items,
        getItemHeight: () => ROW_H,
        height: VIEWPORT_H,
        bodyAttrs: { role: "grid", "aria-rowcount": 6 },
      },
      slots: {
        prepend: `<div class="toolbar" />`,
        head: `<div class="header-row" />`,
        default: `<div class="row" />`,
      },
    });
    await nextTick();

    const body = wrapper.get("[role=grid]");
    expect(body.attributes("aria-rowcount")).toBe("6");
    expect(body.find(".header-row").exists()).toBe(true);
    expect(body.findAll(".row")).toHaveLength(items.length);
    expect(body.find(".toolbar").exists()).toBe(false);
    wrapper.unmount();
  });

  it("gives each line of cells the lineAttrs", async () => {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items,
        getItemHeight: () => ROW_H,
        height: VIEWPORT_H,
        perLine: 2,
        lineAttrs: { role: "row" },
      },
      slots: { default: `<div role="gridcell" />` },
    });
    await nextTick();

    const rows = wrapper.findAll("[role=row]");

    expect(rows).toHaveLength(Math.ceil(items.length / 2));
    expect(rows[0]?.findAll("[role=gridcell]")).toHaveLength(2);
    wrapper.unmount();
  });

  it("merges a lineAttrs class and style with the line's own", async () => {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items,
        getItemHeight: () => ROW_H,
        height: VIEWPORT_H,
        lineAttrs: {
          class: "mine",
          style: "color: red; transform: none",
        },
      },
      slots: { default: `<div class="row" />` },
    });
    await nextTick();

    const line = wrapper.findAll(".r-virtual-scroller__item")[1]!;

    expect(line.classes()).toContain("mine");
    expect(line.attributes("style")).toContain("color: red");
    expect(line.attributes("style")).toContain("translateY(100px)");
    wrapper.unmount();
  });
});

describe("RVirtualScroller resize", () => {
  const many = Array.from({ length: 50 }, (_, id) => ({ id }));

  async function mountObserved() {
    const ro = stubResizeObserver();
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: many,
        getItemHeight: () => ROW_H,
        height: VIEWPORT_H,
        overscanLines: 0,
      },
      slots: {
        prepend: `<div class="toolbar" />`,
        default: `<div class="row" />`,
      },
    });
    await nextTick();
    return { ro, wrapper };
  }

  function lastRange(
    wrapper: Awaited<ReturnType<typeof mountObserved>>["wrapper"],
  ) {
    return wrapper.emitted("update:viewportRange")?.at(-1)?.[0];
  }

  it("re-measures the viewport when the container resizes", async () => {
    const { ro, wrapper } = await mountObserved();
    expect(wrapper.findAll(".row")).toHaveLength(5);

    Object.defineProperty(wrapper.element, "clientHeight", { value: 200 });
    ro.resize(wrapper.element, 0, 200);
    await nextTick();

    expect(wrapper.findAll(".row")).toHaveLength(2);
    wrapper.unmount();
  });

  it("re-reads the inner offset when a band above it resizes", async () => {
    const { ro, wrapper } = await mountObserved();
    const inner = wrapper.get(".r-virtual-scroller__inner").element;
    wrapper.element.scrollTop = 300;
    await wrapper.trigger("scroll");
    expect(lastRange(wrapper)).toEqual({ first: 3, last: 7 });

    Object.defineProperty(inner, "offsetTop", { value: 300 });
    ro.resize(wrapper.get(".r-virtual-scroller__prepend").element, 0, 300);
    await nextTick();

    expect(lastRange(wrapper)).toEqual({ first: 0, last: 4 });
    wrapper.unmount();
  });

  it("stops observing on unmount", async () => {
    const { ro, wrapper } = await mountObserved();
    const container = wrapper.element;
    const band = wrapper.get(".r-virtual-scroller__prepend").element;
    expect(ro.isObserved(container)).toBe(true);
    expect(ro.isObserved(band)).toBe(true);

    wrapper.unmount();

    expect(ro.isObserved(container)).toBe(false);
    expect(ro.isObserved(band)).toBe(false);
  });
});

describe("RVirtualScroller scrollTo", () => {
  it("updates the exposed offset without waiting for a scroll event", async () => {
    const wrapper = await mountScroller();
    wrapper.element.scrollTop = 300;
    wrapper.element.dispatchEvent(new Event("scroll"));
    expect(wrapper.vm.scrollTop).toBe(300);

    wrapper.vm.scrollTo(0);

    expect(wrapper.element.scrollTop).toBe(0);
    expect(wrapper.vm.scrollTop).toBe(0);
    wrapper.unmount();
  });

  it("jumps instead of animating when reduced motion is on", async () => {
    reducedMotion.value = true;
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: Array.from({ length: 50 }, (_, id) => ({ id })),
        getItemHeight: ROW_H,
        height: VIEWPORT_H,
      },
      slots: { default: `<div class="row" />` },
    });
    await nextTick();
    const animate = vi.fn();
    wrapper.element.scrollTo = animate;

    wrapper.vm.scrollToIndex(30, { behavior: "smooth" });

    expect(animate).not.toHaveBeenCalled();
    expect(wrapper.vm.scrollTop).toBe(3000);
    reducedMotion.value = false;
    wrapper.unmount();
  });
});

describe("RVirtualScroller pageScroll", () => {
  const many = Array.from({ length: 50 }, (_, id) => ({ id }));
  let pageY = 0;

  function setPageScroll(top: number) {
    pageY = top;
    Object.defineProperty(window, "scrollY", {
      configurable: true,
      get: () => pageY,
    });
  }

  async function mountPage(bottomInset = 0, topInset = 0) {
    setPageScroll(0);
    Object.defineProperty(window, "innerHeight", {
      configurable: true,
      value: VIEWPORT_H,
    });
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: many,
        getItemHeight: () => ROW_H,
        overscanLines: 0,
        pageScroll: true,
        topInset,
        bottomInset,
      },
      slots: { default: `<div class="row" />` },
    });
    await nextTick();
    return wrapper;
  }

  it("windows the rows on the document's scroll", async () => {
    const wrapper = await mountPage();
    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400]);

    setPageScroll(2000);
    window.dispatchEvent(new Event("scroll"));
    await nextTick();

    expect(wrapper.vm.scrollTop).toBe(2000);
    expect(tops(wrapper)[0]).toBe(2000);
    wrapper.unmount();
  });

  it("lets the list take its full height instead of scrolling itself", async () => {
    const wrapper = await mountPage();
    const style = wrapper.attributes("style") ?? "";
    expect(style).toContain("overflow: visible");
    expect(style).not.toContain("height");
    wrapper.unmount();
  });

  it("tracks how far down the page the list starts", async () => {
    const ro = stubResizeObserver();
    const wrapper = await mountPage();
    const inner = wrapper.get(".r-virtual-scroller__inner").element;
    // The list's page offset: whatever sits above it in the document.
    let above = 0;
    vi.spyOn(inner, "getBoundingClientRect").mockImplementation(
      () => ({ top: above - window.scrollY }) as DOMRect,
    );

    above = 1000;
    ro.resize(document.body, 0, 6000);
    setPageScroll(1300);
    window.dispatchEvent(new Event("scroll"));
    await nextTick();
    expect(tops(wrapper)[0]).toBe(300);

    const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    wrapper.vm.scrollToIndex(10);
    expect(scrollTo).toHaveBeenLastCalledWith({
      top: 2000,
      behavior: "instant",
    });

    // Content above the list grows: the rows and the jump target follow it.
    above = 1500;
    ro.resize(document.body, 0, 6500);
    await nextTick();
    expect(tops(wrapper)[0]).toBe(0);
    wrapper.vm.scrollToIndex(10);
    expect(scrollTo).toHaveBeenLastCalledWith({
      top: 2500,
      behavior: "instant",
    });

    scrollTo.mockRestore();
    wrapper.unmount();
  });

  it("counts only the rows inside the viewport when the list starts below its top", async () => {
    const ro = stubResizeObserver();
    const wrapper = await mountPage();
    const inner = wrapper.get(".r-virtual-scroller__inner").element;
    let above = 350;
    vi.spyOn(inner, "getBoundingClientRect").mockImplementation(
      () => ({ top: above - window.scrollY }) as DOMRect,
    );
    ro.resize(document.body, 0, 6000);
    await nextTick();
    // 150px of a 500px viewport shows the list: rows 0 and 1.
    expect(tops(wrapper)).toEqual([0, 100]);

    // Entirely below the viewport: nothing to render or fetch.
    above = 800;
    ro.resize(document.body, 0, 6000);
    await nextTick();
    expect(tops(wrapper)).toEqual([]);
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: -1,
    });
    wrapper.unmount();
  });

  it("scrolls the window", async () => {
    const wrapper = await mountPage(0, 50);
    const scrollTo = vi
      .spyOn(window, "scrollTo")
      .mockImplementation(((opts: ScrollToOptions) =>
        setPageScroll(opts.top ?? 0)) as typeof window.scrollTo);

    wrapper.vm.scrollTo(700);
    expect(scrollTo).toHaveBeenCalledWith({ top: 700, behavior: "instant" });
    expect(wrapper.vm.scrollTop).toBe(700);

    wrapper.vm.scrollToIndex(10, { behavior: "smooth" });
    expect(scrollTo).toHaveBeenLastCalledWith({
      top: 950,
      behavior: "smooth",
    });
    scrollTo.mockRestore();
    wrapper.unmount();
  });

  it("smooth scrolls the whole way when asked, however far", async () => {
    const wrapper = await mountPage();
    const scrollTo = vi
      .spyOn(window, "scrollTo")
      .mockImplementation(((opts: ScrollToOptions) =>
        setPageScroll(opts.top ?? 0)) as typeof window.scrollTo);

    wrapper.vm.scrollToIndex(30, { behavior: "smooth" });

    expect(scrollTo.mock.calls).toEqual([[{ top: 3000, behavior: "smooth" }]]);
    scrollTo.mockRestore();
    wrapper.unmount();
  });

  it("jumps to jumpBeyond screens short of a far target, then smooth scrolls", async () => {
    const wrapper = await mountPage();
    const scrollTo = vi
      .spyOn(window, "scrollTo")
      .mockImplementation(((opts: ScrollToOptions) =>
        setPageScroll(opts.top ?? 0)) as typeof window.scrollTo);

    wrapper.vm.scrollToIndex(30, { behavior: "smooth", jumpBeyond: 1 });

    expect(scrollTo.mock.calls).toEqual([
      [{ top: 2500, behavior: "instant" }],
      [{ top: 3000, behavior: "smooth" }],
    ]);
    scrollTo.mockRestore();
    wrapper.unmount();
  });

  it("leaves a move within jumpBeyond screens whole", async () => {
    const wrapper = await mountPage();
    const scrollTo = vi
      .spyOn(window, "scrollTo")
      .mockImplementation(((opts: ScrollToOptions) =>
        setPageScroll(opts.top ?? 0)) as typeof window.scrollTo);

    wrapper.vm.scrollToIndex(30, { behavior: "smooth", jumpBeyond: 6 });

    expect(scrollTo.mock.calls).toEqual([[{ top: 3000, behavior: "smooth" }]]);
    scrollTo.mockRestore();
    wrapper.unmount();
  });

  it("leaves rows behind the bottom inset out of visibleRange only", async () => {
    const wrapper = await mountPage(100);

    // The bottom 100px of the 500px viewport hides row 4.
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 3,
    });
    // Rendering still follows viewportRange.
    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400]);

    // Row 10 starts exactly where the inset begins, so visibleRange leaves it out.
    setPageScroll(600);
    window.dispatchEvent(new Event("scroll"));
    await nextTick();
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 6,
      last: 10,
    });
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 6,
      last: 9,
    });
    wrapper.unmount();
  });

  it("counts a partly covered row as visible, and none under a full-height inset", async () => {
    const wrapper = await mountPage(60);

    // Row 4 starts at 400px, so 40px of it shows above the 60px inset.
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });

    // An inset covering the whole viewport leaves no visible rows.
    await wrapper.setProps({ bottomInset: VIEWPORT_H });
    await nextTick();
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: -1,
    });
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    wrapper.unmount();
  });

  it("leaves rows behind the top inset out of visibleRange only", async () => {
    // The top 150px hides row 0 and half of row 1, the bottom 100px row 4.
    const wrapper = await mountPage(100, 150);

    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 1,
      last: 3,
    });

    // Insets that meet leave no visible rows.
    await wrapper.setProps({ topInset: VIEWPORT_H - 100 });
    await nextTick();
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: -1,
    });
    wrapper.unmount();
  });
});

describe("RVirtualScroller sizes and gaps", () => {
  async function mountWith(props: Record<string, unknown>) {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: { items, height: VIEWPORT_H, overscanLines: 0, ...props },
      slots: { default: `<div class="row" />` },
    });
    await nextTick();
    return wrapper;
  }

  it("takes a number as the size of every item", async () => {
    const wrapper = await mountWith({ getItemHeight: ROW_H });

    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400]);
    expect(innerHeight(wrapper)).toBe(500);
    wrapper.unmount();
  });

  it("prefers getItemSize over getItemHeight", async () => {
    const wrapper = await mountWith({ getItemHeight: 50, getItemSize: ROW_H });

    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400]);
    wrapper.unmount();
  });

  it("puts mainGap between lines but not after the last", async () => {
    const wrapper = await mountWith({ getItemHeight: ROW_H, mainGap: 10 });

    expect(tops(wrapper)).toEqual([0, 110, 220, 330, 440]);
    expect(innerHeight(wrapper)).toBe(540);
    wrapper.unmount();
  });

  it("keeps mainGap in a size function's table too", async () => {
    const wrapper = await mountWith({
      getItemHeight: () => ROW_H,
      mainGap: 10,
    });

    expect(tops(wrapper)).toEqual([0, 110, 220, 330, 440]);
    expect(innerHeight(wrapper)).toBe(540);
    wrapper.unmount();
  });
});

describe("RVirtualScroller perLine", () => {
  const many = Array.from({ length: 50 }, (_, id) => ({ id }));

  async function mountGrid(props: Record<string, unknown>) {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: many,
        getItemHeight: ROW_H,
        height: VIEWPORT_H,
        overscanLines: 0,
        ...props,
      },
      slots: { default: `<div class="cell-content" />` },
    });
    await nextTick();
    return wrapper;
  }

  function range(wrapper: Awaited<ReturnType<typeof mountGrid>>) {
    return wrapper.emitted("update:viewportRange")?.at(-1)?.[0];
  }

  it("groups items into lines of perLine cells", async () => {
    const wrapper = await mountGrid({ items: many.slice(0, 10), perLine: 3 });

    const lines = wrapper.findAll(".r-virtual-scroller__item");
    expect(
      lines.map((l) => l.findAll(".r-virtual-scroller__cell").length),
    ).toEqual([3, 3, 3, 1]);
    expect(tops(wrapper)).toEqual([0, 100, 200, 300]);
    expect(innerHeight(wrapper)).toBe(400);
    wrapper.unmount();
  });

  it("reports ranges in items, not lines", async () => {
    const wrapper = await mountGrid({ perLine: 4 });
    expect(range(wrapper)).toEqual({ first: 0, last: 19 });

    // 13 lines; the viewport 300 to 800 touches lines 3 to 7.
    wrapper.element.scrollTop = 300;
    await wrapper.trigger("scroll");

    expect(range(wrapper)).toEqual({ first: 12, last: 31 });
    wrapper.unmount();
  });

  it("reports the rendered range in items, overscan lines included", async () => {
    const wrapper = await mountGrid({ perLine: 4, overscanLines: 2 });

    wrapper.element.scrollTop = 300;
    await wrapper.trigger("scroll");

    expect(wrapper.emitted("update:renderedRange")?.at(-1)?.[0]).toEqual({
      first: 4,
      last: 39,
    });
    expect(range(wrapper)).toEqual({ first: 12, last: 31 });
    wrapper.unmount();
  });

  it("leaves the scroll alone when the nearest line is in view", async () => {
    const wrapper = await mountGrid({ perLine: 4 });
    wrapper.element.scrollTop = 300;
    await wrapper.trigger("scroll");

    wrapper.vm.scrollToIndex(20, { block: "nearest" });

    expect(wrapper.element.scrollTop).toBe(300);
    wrapper.unmount();
  });

  it("brings a line below the view up to its bottom edge", async () => {
    const wrapper = await mountGrid({ perLine: 4 });
    wrapper.element.scrollTop = 300;
    await wrapper.trigger("scroll");

    wrapper.vm.scrollToIndex(40, { block: "nearest" });

    expect(wrapper.element.scrollTop).toBe(600);
    wrapper.unmount();
  });

  it("brings a line above the view down to its top edge", async () => {
    const wrapper = await mountGrid({ perLine: 4 });
    wrapper.element.scrollTop = 300;
    await wrapper.trigger("scroll");

    wrapper.vm.scrollToIndex(4, { block: "nearest" });

    expect(wrapper.element.scrollTop).toBe(100);
    wrapper.unmount();
  });

  it("centres a line in the view", async () => {
    const wrapper = await mountGrid({ perLine: 4 });

    wrapper.vm.scrollToIndex(40, { block: "center" });

    expect(wrapper.element.scrollTop).toBe(1000 + 50 - 250);
    wrapper.unmount();
  });

  it("brings a line to the bottom edge with block end", async () => {
    const wrapper = await mountGrid({ perLine: 4 });

    wrapper.vm.scrollToIndex(40, { block: "end" });

    expect(wrapper.element.scrollTop).toBe(1100 - 500);
    wrapper.unmount();
  });

  it("clamps the last range to the final, partial line", async () => {
    const wrapper = await mountGrid({
      items: many.slice(0, 10),
      perLine: 4,
    });

    expect(range(wrapper)).toEqual({ first: 0, last: 9 });
    wrapper.unmount();
  });

  it("sizes a line by its tallest cell", async () => {
    const heights = [40, 100, 30, 30];
    const wrapper = await mountGrid({
      items: many.slice(0, 4),
      perLine: 2,
      getItemHeight: (_: unknown, i: number) => heights[i],
    });

    const lines = wrapper.findAll(".r-virtual-scroller__item");
    expect(tops(wrapper)).toEqual([0, 100]);
    expect(lines[0]?.attributes("style")).toContain("height: 100px");
    expect(lines[1]?.attributes("style")).toContain("height: 30px");
    expect(innerHeight(wrapper)).toBe(130);
    wrapper.unmount();
  });

  it("spaces the cells of a line by crossGap", async () => {
    const wrapper = await mountGrid({ perLine: 2, crossGap: 8 });

    expect(
      wrapper.get(".r-virtual-scroller__item").attributes("style"),
    ).toContain("gap: 8px");
    wrapper.unmount();
  });

  it("gives every cell the same share, even in a partial last line", async () => {
    const wrapper = await mountGrid({
      items: many.slice(0, 5),
      perLine: 3,
      crossGap: 8,
    });

    const lines = wrapper.findAll(".r-virtual-scroller__item");
    expect(
      lines.map((l) => l.findAll(".r-virtual-scroller__cell").length),
    ).toEqual([3, 2]);
    for (const line of lines) {
      expect(line.attributes("style")).toContain(
        "--r-virtual-scroller-cell: calc((100% - 16px) / 3)",
      );
    }
    wrapper.unmount();
  });

  it("scrolls to the line that holds the item", async () => {
    const wrapper = await mountGrid({ perLine: 2 });

    wrapper.vm.scrollToIndex(7);

    expect(wrapper.element.scrollTop).toBe(300);
    wrapper.unmount();
  });

  it("renders a single cell without a wrapper when perLine is 1", async () => {
    const wrapper = await mountGrid({ perLine: 1 });

    expect(wrapper.find(".r-virtual-scroller__cell").exists()).toBe(false);
    expect(wrapper.findAll(".cell-content")).toHaveLength(5);
    wrapper.unmount();
  });
});

describe("RVirtualScroller horizontal", () => {
  const VIEWPORT_W = 500;
  const many = Array.from({ length: 50 }, (_, id) => ({ id }));
  const clientWidth = Object.getOwnPropertyDescriptor(
    HTMLElement.prototype,
    "clientWidth",
  );
  beforeAll(() => {
    Object.defineProperty(HTMLElement.prototype, "clientWidth", {
      configurable: true,
      get: () => VIEWPORT_W,
    });
  });
  afterAll(() => {
    if (clientWidth) {
      Object.defineProperty(HTMLElement.prototype, "clientWidth", clientWidth);
    }
  });

  async function mountRow(props: Record<string, unknown> = {}) {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: many,
        getItemHeight: ROW_H,
        orientation: "horizontal",
        height: 200,
        overscanLines: 0,
        ...props,
      },
      slots: {
        prepend: `<div class="toolbar" />`,
        default: `<div class="cell-content" />`,
      },
    });
    await nextTick();
    return wrapper;
  }

  function lefts(wrapper: Awaited<ReturnType<typeof mountRow>>): number[] {
    return wrapper.findAll(".r-virtual-scroller__item").map((el) => {
      const match = /translateX\((-?[\d.]+)px\)/.exec(
        el.attributes("style") ?? "",
      );
      return Number(match?.[1]);
    });
  }

  it("lays lines out along x and sizes the inner by width", async () => {
    const wrapper = await mountRow();

    expect(lefts(wrapper)).toEqual([0, 100, 200, 300, 400]);
    const inner = wrapper.get(".r-virtual-scroller__inner").attributes("style");
    expect(inner).toContain("width: 5000px");
    expect(wrapper.attributes("style")).toContain("overflow-x: auto");
    wrapper.unmount();
  });

  it("windows on scrollLeft", async () => {
    const wrapper = await mountRow();
    wrapper.element.scrollLeft = 300;
    await wrapper.trigger("scroll");

    expect(wrapper.vm.scrollTop).toBe(300);
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 3,
      last: 7,
    });
    wrapper.unmount();
  });

  it("scrolls the horizontal axis to an index", async () => {
    const wrapper = await mountRow();

    wrapper.vm.scrollToIndex(20);

    expect(wrapper.element.scrollLeft).toBe(2000);
    wrapper.unmount();
  });

  it("stacks perLine cells down each column", async () => {
    const wrapper = await mountRow({ perLine: 2 });

    // 25 columns of 2 cells; the viewport holds 5.
    expect(wrapper.findAll(".r-virtual-scroller__item")).toHaveLength(5);
    expect(wrapper.findAll(".r-virtual-scroller__cell")).toHaveLength(10);
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 9,
    });
    wrapper.unmount();
  });

  it("renders the prepend, sticky and head slots left of the rows", async () => {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: many,
        getItemHeight: ROW_H,
        orientation: "horizontal",
        height: 200,
        overscanLines: 0,
        bodyAttrs: { role: "grid" },
      },
      slots: {
        prepend: `<div class="toolbar" />`,
        sticky: `<div class="pinned" />`,
        head: `<div class="header-cell" />`,
        default: `<div class="cell-content" />`,
      },
    });
    await nextTick();

    expect(wrapper.attributes("class")).toContain(
      "r-virtual-scroller--horizontal",
    );
    expect(wrapper.find(".r-virtual-scroller__prepend .toolbar").exists()).toBe(
      true,
    );
    expect(wrapper.get(".r-virtual-scroller__sticky").classes()).toContain(
      "r-virtual-scroller__sticky--horizontal",
    );
    // The head sits inside the body, ahead of the rows, like the prepend does not.
    const body = wrapper.get("[role=grid]");
    expect(body.find(".r-virtual-scroller__head .header-cell").exists()).toBe(
      true,
    );
    expect(body.find(".toolbar").exists()).toBe(false);
    wrapper.unmount();
  });

  it("offsets the rows by the bands to their left", async () => {
    const ro = stubResizeObserver();
    const wrapper = await mountRow();
    const inner = wrapper.get(".r-virtual-scroller__inner").element;
    wrapper.element.scrollLeft = 300;
    await wrapper.trigger("scroll");
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 3,
      last: 7,
    });

    // A 300px band left of the rows: the same scroll position now shows the start.
    Object.defineProperty(inner, "offsetLeft", { value: 300 });
    ro.resize(wrapper.get(".r-virtual-scroller__prepend").element, 300, 200);
    await nextTick();

    expect(wrapper.vm.innerOffsetTop).toBe(300);
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    wrapper.unmount();
  });

  it("leaves rows behind the insets out of visibleRange only", async () => {
    const wrapper = await mountRow({ topInset: 100, bottomInset: 100 });

    // The 500px viewport holds columns 0 to 4. The insets cover the first and
    // the last, so the visible ones are 1 to 3.
    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 1,
      last: 3,
    });
    wrapper.unmount();
  });

  it("lands an index past the top inset", async () => {
    const wrapper = await mountRow({ topInset: 64 });

    wrapper.vm.scrollToIndex(20);

    expect(wrapper.element.scrollLeft).toBe(2000 - 64);
    wrapper.unmount();
  });
});

describe("RVirtualScroller sections", () => {
  // Lines: H0 [1 2] [3] | H4 [5 6] [7 8] | H9 [10 11], 100px each.
  const sectionItems = Array.from({ length: 12 }, (_, id) => ({ id }));
  const sections = [{ start: 0 }, { start: 4 }, { start: 9 }];

  async function mountSections(extra: Record<string, unknown> = {}) {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: sectionItems,
        getItemHeight: ROW_H,
        perLine: 2,
        sections,
        height: VIEWPORT_H,
        ...extra,
      },
      slots: { default: `<div class="row" />` },
    });
    await nextTick();
    return wrapper;
  }

  const bodyLines = (wrapper: Scroller) =>
    wrapper.findAll(
      ".r-virtual-scroller__item:not(.r-virtual-scroller__item--pinned)",
    );

  it("gives the header lines the lineAttrs too", async () => {
    const wrapper = await mountSections({ lineAttrs: { role: "row" } });

    const header = wrapper.get(".r-virtual-scroller__item--pinned");

    expect(header.attributes("role")).toBe("row");
    wrapper.unmount();
  });

  it("boxes each section, with a header line and a restarted body", async () => {
    const wrapper = await mountSections();

    expect(wrapper.findAll(".r-virtual-scroller__section")).toHaveLength(3);
    expect(wrapper.findAll(".r-virtual-scroller__item--pinned")).toHaveLength(
      3,
    );
    expect(
      bodyLines(wrapper).map(
        (line) => line.findAll(".r-virtual-scroller__cell").length,
      ),
    ).toEqual([2, 1, 2, 2, 2]);
    expect(innerHeight(wrapper)).toBe(800);
    const boxes = wrapper
      .findAll(".r-virtual-scroller__section")
      .map((box) => box.attributes("style"));
    expect(boxes[0]).toContain("top: 0px");
    expect(boxes[0]).toContain("height: 300px");
    expect(boxes[2]).toContain("top: 600px");
    expect(boxes[2]).toContain("height: 200px");
    wrapper.unmount();
  });

  it("keeps a section's header mounted after its body scrolls away", async () => {
    const wrapper = await mountSections({ overscanLines: 0 });
    wrapper.element.scrollTop = 200;
    await wrapper.trigger("scroll");

    expect(
      wrapper.findAll(".r-virtual-scroller__item--pinned").length,
    ).toBeGreaterThan(0);
    expect(wrapper.vm.activeSection).toBe(0);
    wrapper.unmount();
  });

  it("reports the active section as the next one arrives", async () => {
    const wrapper = await mountSections();
    expect(wrapper.emitted("update:activeSection")?.at(-1)).toEqual([0]);

    wrapper.element.scrollTop = 350;
    await wrapper.trigger("scroll");
    expect(wrapper.emitted("update:activeSection")?.at(-1)).toEqual([1]);
    wrapper.unmount();
  });

  it("leaves the pinned header out of the visible range", async () => {
    const wrapper = await mountSections();
    wrapper.element.scrollTop = 150;
    await wrapper.trigger("scroll");

    expect(wrapper.emitted("update:viewportRange")?.at(-1)?.[0]).toEqual({
      first: 1,
      last: 9,
    });
    expect(wrapper.emitted("update:visibleRange")?.at(-1)?.[0]).toEqual({
      first: 3,
      last: 9,
    });
    wrapper.unmount();
  });

  it("lands a body item below its header and a header on top", async () => {
    const wrapper = await mountSections();

    wrapper.vm.scrollToIndex(5);
    expect(wrapper.vm.scrollTop).toBe(300);
    wrapper.vm.scrollToIndex(4);
    expect(wrapper.vm.scrollTop).toBe(300);
    wrapper.vm.scrollToIndex(10);
    expect(wrapper.vm.scrollTop).toBe(600);
    wrapper.unmount();
  });

  it("starts the first section's lead-in without a header", async () => {
    const wrapper = await mountSections({ sections: [{ start: 3 }] });

    expect(wrapper.findAll(".r-virtual-scroller__section")).toHaveLength(2);
    expect(wrapper.findAll(".r-virtual-scroller__item--pinned")).toHaveLength(
      1,
    );
    expect(wrapper.emitted("update:activeSection")?.at(-1)).toEqual([-1]);
    wrapper.unmount();
  });
});

describe("RVirtualScroller horizontal sections", () => {
  const VIEWPORT_W = 500;
  const clientWidth = Object.getOwnPropertyDescriptor(
    HTMLElement.prototype,
    "clientWidth",
  );
  beforeAll(() => {
    Object.defineProperty(HTMLElement.prototype, "clientWidth", {
      configurable: true,
      get: () => VIEWPORT_W,
    });
  });
  afterAll(() => {
    if (clientWidth) {
      Object.defineProperty(HTMLElement.prototype, "clientWidth", clientWidth);
    }
  });

  // Columns of 2 rows: H0 [1 2] [3] | H4 [5 6] [7 8] | H9 [10 11], 100px wide.
  const sectionItems = Array.from({ length: 12 }, (_, id) => ({ id }));

  async function mountColumns(extra: Record<string, unknown> = {}) {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: sectionItems,
        getItemHeight: ROW_H,
        orientation: "horizontal",
        perLine: 2,
        sections: [{ start: 0 }, { start: 4 }, { start: 9 }],
        height: 200,
        ...extra,
      },
      slots: { default: `<div class="cell-content" />` },
    });
    await nextTick();
    return wrapper;
  }

  it("boxes each section along the x axis", async () => {
    const wrapper = await mountColumns();
    const boxes = wrapper
      .findAll(".r-virtual-scroller__section")
      .map((box) => box.attributes("style"));

    expect(boxes).toHaveLength(3);
    expect(boxes[0]).toContain("left: 0px");
    expect(boxes[0]).toContain("width: 300px");
    expect(boxes[1]).toContain("left: 300px");
    expect(boxes[2]).toContain("left: 600px");
    expect(boxes[2]).toContain("width: 200px");
    wrapper.unmount();
  });

  it("pins each header from the left inset, as a full-height column", async () => {
    const wrapper = await mountColumns({ topInset: 64 });
    const header = wrapper.get(".r-virtual-scroller__item--pinned");

    expect(header.attributes("style")).toContain("left: 64px");
    expect(header.attributes("style")).toContain("height: 100%");
    expect(header.attributes("style")).toContain("width: 100px");
    wrapper.unmount();
  });

  it("restarts the rows after each header and leaves the last column ragged", async () => {
    const wrapper = await mountColumns({ crossGap: 8 });
    const columns = wrapper.findAll(
      ".r-virtual-scroller__item:not(.r-virtual-scroller__item--pinned)",
    );

    expect(
      columns.map((c) => c.findAll(".r-virtual-scroller__cell").length),
    ).toEqual([2, 1, 2, 2, 2]);
    // Each column keeps a two-row share, so the lone cell is not stretched.
    for (const column of columns) {
      expect(column.attributes("style")).toContain("(100% - 8px) / 2");
    }
    wrapper.unmount();
  });

  it("pins by scrollLeft and reports the section there", async () => {
    const wrapper = await mountColumns();
    wrapper.element.scrollLeft = 350;
    await wrapper.trigger("scroll");

    expect(wrapper.emitted("update:activeSection")?.at(-1)).toEqual([1]);
    wrapper.vm.scrollToIndex(5);
    expect(wrapper.vm.scrollTop).toBe(300);
    wrapper.unmount();
  });
});

describe("RVirtualScroller row updates", () => {
  const manyItems = Array.from({ length: 50 }, (_, id) => ({ id }));

  async function mountRows() {
    const suffix = ref("");
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: manyItems,
        getItemHeight: () => ROW_H,
        height: VIEWPORT_H,
        overscanLines: 0,
      },
      slots: {
        default: ({ index }: { index: number }) =>
          h("div", { class: "row" }, `row ${index}${suffix.value}`),
      },
    });
    await nextTick();
    return { wrapper, suffix };
  }

  it("updates a row when its item is edited in place", async () => {
    const editable = reactive(
      Array.from({ length: 5 }, (_, id) => ({ id, done: false })),
    );
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: editable,
        getItemHeight: () => ROW_H,
        height: VIEWPORT_H,
      },
      slots: {
        default: ({ item }: { item: unknown }) => {
          const { id, done } = item as { id: number; done: boolean };
          return h("div", { class: "row" }, `${id}:${done}`);
        },
      },
    });
    await nextTick();

    editable[2]!.done = true;
    await nextTick();

    expect(wrapper.findAll(".row")[2]!.text()).toBe("2:true");
    wrapper.unmount();
  });

  it("still updates a row when state its slot reads changes", async () => {
    const { wrapper, suffix } = await mountRows();

    suffix.value = "!";
    await nextTick();

    expect(wrapper.findAll(".row").map((row) => row.text())).toEqual([
      "row 0!",
      "row 1!",
      "row 2!",
      "row 3!",
      "row 4!",
    ]);
    wrapper.unmount();
  });
});
