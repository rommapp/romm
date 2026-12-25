import { mount } from "@vue/test-utils";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { h, nextTick, reactive, ref } from "vue";
import { stubResizeObserver } from "@/test-utils/resizeObserver";
import RVirtualScroller from "./RVirtualScroller.vue";

type ScrollerProps = Parameters<typeof RVirtualScroller<{ id: number }>>[0];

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
const items = Array.from({ length: 5 }, (_, id) => ({ id }));

async function mountScroller(offsetShift?: { fromIndex: number; px: number }) {
  const wrapper = mount(RVirtualScroller, {
    attachTo: document.body,
    props: {
      items,
      getItemThicknessPx: () => ROW_H,
      height: VIEWPORT_H,
      offsetShift,
    } satisfies ScrollerProps,
    slots: { default: `<div class="row" />` },
  });
  // The viewport is measured on mount, so the first render has no rows yet.
  await nextTick();
  return wrapper;
}

type Scroller = Awaited<ReturnType<typeof mountScroller>>;

/** Each rendered row's y, read off the transform the scroller writes. */
function tops(wrapper: Pick<Scroller, "findAll">): number[] {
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
        getItemThicknessPx: () => ROW_H,
        height: VIEWPORT_H,
        bodyAttrs: { role: "grid", "aria-rowcount": 6 },
      } satisfies ScrollerProps,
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
});

describe("RVirtualScroller resize", () => {
  const many = Array.from({ length: 50 }, (_, id) => ({ id }));

  async function mountObserved() {
    const ro = stubResizeObserver();
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: many,
        getItemThicknessPx: () => ROW_H,
        height: VIEWPORT_H,
        overscanTracks: 0,
      } satisfies ScrollerProps,
      slots: {
        prepend: `<div class="toolbar" />`,
        default: `<div class="row" />`,
      },
    });
    await nextTick();
    return { ro, wrapper };
  }

  function lastBounds(
    wrapper: Awaited<ReturnType<typeof mountObserved>>["wrapper"],
  ) {
    return wrapper.emitted("update:viewportBounds")?.at(-1)?.[0];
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

  it("re-reads the list start when a band above it resizes", async () => {
    const { ro, wrapper } = await mountObserved();
    const inner = wrapper.get(".r-virtual-scroller__inner").element;
    wrapper.element.scrollTop = 300;
    await wrapper.trigger("scroll");
    expect(lastBounds(wrapper)).toEqual({ first: 3, last: 7 });

    Object.defineProperty(inner, "offsetTop", { value: 300 });
    ro.resize(wrapper.get(".r-virtual-scroller__prepend").element, 0, 300);
    await nextTick();

    expect(lastBounds(wrapper)).toEqual({ first: 0, last: 4 });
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
    expect(wrapper.vm.scrollStartPx).toBe(300);

    wrapper.vm.scrollTo(0);

    expect(wrapper.element.scrollTop).toBe(0);
    expect(wrapper.vm.scrollStartPx).toBe(0);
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

  async function mountPage(endInsetPx = 0, startInsetPx = 0) {
    setPageScroll(0);
    Object.defineProperty(window, "innerHeight", {
      configurable: true,
      value: VIEWPORT_H,
    });
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: many,
        getItemThicknessPx: () => ROW_H,
        overscanTracks: 0,
        pageScroll: true,
        startInsetPx,
        endInsetPx,
      } satisfies ScrollerProps,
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

    expect(wrapper.vm.scrollStartPx).toBe(2000);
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
    expect(wrapper.emitted("update:viewportBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: -1,
    });
    wrapper.unmount();
  });

  it("scrolls the window", async () => {
    const wrapper = await mountPage();
    const scrollTo = vi
      .spyOn(window, "scrollTo")
      .mockImplementation(((opts: ScrollToOptions) =>
        setPageScroll(opts.top ?? 0)) as typeof window.scrollTo);

    wrapper.vm.scrollTo(700);
    expect(scrollTo).toHaveBeenCalledWith({ top: 700, behavior: "instant" });
    expect(wrapper.vm.scrollStartPx).toBe(700);

    wrapper.vm.scrollToIndex(10, { smooth: true, stickyOffsetPx: 50 });
    expect(scrollTo).toHaveBeenLastCalledWith({
      top: 950,
      behavior: "smooth",
    });
    scrollTo.mockRestore();
    wrapper.unmount();
  });

  it("jumps instead of smooth scrolling over more than three viewports", async () => {
    const wrapper = await mountPage();
    const scrollTo = vi
      .spyOn(window, "scrollTo")
      .mockImplementation(((opts: ScrollToOptions) =>
        setPageScroll(opts.top ?? 0)) as typeof window.scrollTo);

    // Row 30 sits 3000px down, six 500px viewports away.
    wrapper.vm.scrollToIndex(30, { smooth: true });
    expect(scrollTo).toHaveBeenLastCalledWith({
      top: 3000,
      behavior: "instant",
    });
    expect(wrapper.vm.scrollStartPx).toBe(3000);
    scrollTo.mockRestore();
    wrapper.unmount();
  });

  it("leaves rows behind the end inset out of visibleBounds only", async () => {
    const wrapper = await mountPage(100);

    // The bottom 100px of the 500px viewport hides row 4.
    expect(wrapper.emitted("update:viewportBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    expect(wrapper.emitted("update:visibleBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 3,
    });
    // Rendering still follows viewportBounds.
    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400]);

    // Row 10 starts exactly where the inset begins, so visibleBounds leaves it out.
    setPageScroll(600);
    window.dispatchEvent(new Event("scroll"));
    await nextTick();
    expect(wrapper.emitted("update:viewportBounds")?.at(-1)?.[0]).toEqual({
      first: 6,
      last: 10,
    });
    expect(wrapper.emitted("update:visibleBounds")?.at(-1)?.[0]).toEqual({
      first: 6,
      last: 9,
    });
    wrapper.unmount();
  });

  it("counts a partly covered row as visible, and none under a full-height inset", async () => {
    const wrapper = await mountPage(60);

    // Row 4 starts at 400px, so 40px of it shows above the 60px inset.
    expect(wrapper.emitted("update:visibleBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });

    // An inset covering the whole viewport leaves no visible rows.
    await wrapper.setProps({ endInsetPx: VIEWPORT_H });
    await nextTick();
    expect(wrapper.emitted("update:visibleBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: -1,
    });
    expect(wrapper.emitted("update:viewportBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    wrapper.unmount();
  });

  it("leaves rows behind the start inset out of visibleBounds only", async () => {
    // The top 150px hides row 0 and half of row 1, the bottom 100px row 4.
    const wrapper = await mountPage(100, 150);

    expect(wrapper.emitted("update:viewportBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    expect(wrapper.emitted("update:visibleBounds")?.at(-1)?.[0]).toEqual({
      first: 1,
      last: 3,
    });

    // Insets that meet leave no visible rows.
    await wrapper.setProps({ startInsetPx: VIEWPORT_H - 100 });
    await nextTick();
    expect(wrapper.emitted("update:visibleBounds")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: -1,
    });
    wrapper.unmount();
  });
});

describe("RVirtualScroller rows", () => {
  it("renders one positioned row per item, with the slot content directly inside", async () => {
    const wrapper = await mountScroller();

    const rows = wrapper.findAll(".r-virtual-scroller__item");
    expect(rows).toHaveLength(items.length);
    expect(tops(wrapper)).toEqual(items.map((_, i) => i * ROW_H));
    for (const row of rows) {
      expect(row.element.children).toHaveLength(1);
      expect(row.element.firstElementChild?.classList.contains("row")).toBe(
        true,
      );
    }
    wrapper.unmount();
  });

  it("keeps the existing rows' elements when an item is prepended with a stable key", async () => {
    const wrapper = mount(RVirtualScroller<{ id: number }>, {
      attachTo: document.body,
      props: {
        items,
        getItemThicknessPx: () => ROW_H,
        getItemKey: (item) => item.id,
        height: VIEWPORT_H,
      } satisfies ScrollerProps,
      slots: {
        default: ({ item }: { item: { id: number } }) =>
          h("div", { class: "row", "data-id": item.id }),
      },
    });
    await nextTick();

    const before = wrapper.get('[data-id="2"]').element;
    const beforeRow = before.parentElement;

    await wrapper.setProps({ items: [{ id: -1 }, ...items] });
    await nextTick();

    const after = wrapper.get('[data-id="2"]').element;
    expect(after).toBe(before);
    expect(after.parentElement).toBe(beforeRow);
    expect(tops(wrapper)).toEqual([0, 100, 200, 300, 400, 500]);
    expect(
      wrapper.findAll(".row").map((row) => row.attributes("data-id")),
    ).toEqual(["-1", "0", "1", "2", "3", "4"]);
    wrapper.unmount();
  });
});

describe("RVirtualScroller row updates", () => {
  it("updates a row when its item is edited in place", async () => {
    const editable = reactive(
      Array.from({ length: 5 }, (_, id) => ({ id, done: false })),
    );
    const wrapper = mount(RVirtualScroller<{ id: number; done: boolean }>, {
      attachTo: document.body,
      props: {
        items: editable,
        getItemThicknessPx: () => ROW_H,
        height: VIEWPORT_H,
      },
      slots: {
        default: ({ item }: { item: { id: number; done: boolean } }) =>
          h("div", { class: "row" }, `${item.id}:${item.done}`),
      },
    });
    await nextTick();

    for (const row of editable) {
      if (row.id === 2) row.done = true;
    }
    await nextTick();

    expect(wrapper.findAll(".row").map((row) => row.text())).toEqual([
      "0:false",
      "1:false",
      "2:true",
      "3:false",
      "4:false",
    ]);
    wrapper.unmount();
  });

  it("still updates a row when state its slot reads changes", async () => {
    const suffix = ref("");
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: Array.from({ length: 50 }, (_, id) => ({ id })),
        getItemThicknessPx: () => ROW_H,
        height: VIEWPORT_H,
        overscanTracks: 0,
      } satisfies ScrollerProps,
      slots: {
        default: ({ index }: { index: number }) =>
          h("div", { class: "row" }, `row ${index}${suffix.value}`),
      },
    });
    await nextTick();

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

describe("RVirtualScroller renderedBounds", () => {
  const many = Array.from({ length: 50 }, (_, id) => ({ id }));

  async function mountOverscan(list: readonly { id: number }[]) {
    const wrapper = mount(RVirtualScroller, {
      attachTo: document.body,
      props: {
        items: list,
        getItemThicknessPx: () => ROW_H,
        height: VIEWPORT_H,
        overscanTracks: 2,
      } satisfies ScrollerProps,
      slots: { default: `<div class="row" />` },
    });
    await nextTick();
    return wrapper;
  }

  type Overscanned = Awaited<ReturnType<typeof mountOverscan>>;

  function lastRendered(wrapper: Overscanned) {
    return wrapper.emitted("update:renderedBounds")?.at(-1)?.[0];
  }

  function lastViewport(wrapper: Overscanned) {
    return wrapper.emitted("update:viewportBounds")?.at(-1)?.[0];
  }

  it("widens the viewport items by the overscan tracks on each side", async () => {
    const wrapper = await mountOverscan(many);

    wrapper.element.scrollTop = 1000;
    await wrapper.trigger("scroll");

    expect(lastViewport(wrapper)).toEqual({ first: 10, last: 14 });
    expect(lastRendered(wrapper)).toEqual({ first: 8, last: 16 });
    wrapper.unmount();
  });

  it("clamps the rendered items at the first item", async () => {
    const wrapper = await mountOverscan(many);

    expect(lastViewport(wrapper)).toEqual({ first: 0, last: 4 });
    expect(lastRendered(wrapper)).toEqual({ first: 0, last: 6 });
    wrapper.unmount();
  });

  it("clamps the rendered items at the last item", async () => {
    const wrapper = await mountOverscan(many);

    wrapper.element.scrollTop = many.length * ROW_H - VIEWPORT_H;
    await wrapper.trigger("scroll");

    expect(lastViewport(wrapper)).toEqual({ first: 45, last: 49 });
    expect(lastRendered(wrapper)).toEqual({ first: 43, last: 49 });
    wrapper.unmount();
  });

  it("reports no rendered items for an empty list", async () => {
    const wrapper = await mountOverscan([]);

    expect(lastRendered(wrapper)).toEqual({ first: 0, last: -1 });
    wrapper.unmount();
  });
});

describe("RVirtualScroller track search", () => {
  async function mountTracks(
    count: number,
    getItemThicknessPx: (item: { id: number }, index: number) => number,
  ) {
    const wrapper = mount(RVirtualScroller<{ id: number }>, {
      attachTo: document.body,
      props: {
        items: Array.from({ length: count }, (_, id) => ({ id })),
        getItemThicknessPx,
        height: VIEWPORT_H,
        overscanTracks: 0,
      } satisfies ScrollerProps,
      slots: { default: `<div class="row" />` },
    });
    await nextTick();
    return wrapper;
  }

  type Tracks = Awaited<ReturnType<typeof mountTracks>>;

  async function scrollTo(wrapper: Tracks, startPx: number) {
    wrapper.element.scrollTop = startPx;
    await wrapper.trigger("scroll");
  }

  function lastViewport(wrapper: Tracks) {
    return wrapper.emitted("update:viewportBounds")?.at(-1)?.[0];
  }

  it("reports no items and renders no rows for an empty list", async () => {
    const wrapper = await mountTracks(0, () => ROW_H);

    expect(lastViewport(wrapper)).toEqual({ first: 0, last: -1 });
    expect(wrapper.findAll(".row")).toHaveLength(0);
    wrapper.unmount();
  });

  it("leaves out a track that ends at the view's start or starts at its end", async () => {
    const wrapper = await mountTracks(50, () => ROW_H);

    await scrollTo(wrapper, 250);
    expect(lastViewport(wrapper)).toEqual({ first: 2, last: 7 });

    await scrollTo(wrapper, 300);
    expect(lastViewport(wrapper)).toEqual({ first: 3, last: 7 });
    wrapper.unmount();
  });

  it("leaves out zero-thickness tracks that sit on either edge of the view", async () => {
    const wrapper = await mountTracks(20, (_, i) =>
      i === 5 || i === 6 ? 0 : ROW_H,
    );

    expect(lastViewport(wrapper)).toEqual({ first: 0, last: 4 });

    await scrollTo(wrapper, 500);
    expect(lastViewport(wrapper)).toEqual({ first: 7, last: 11 });
    wrapper.unmount();
  });

  it("reports no items for a view past the end of the list", async () => {
    const wrapper = await mountTracks(5, () => ROW_H);

    await scrollTo(wrapper, 400);
    expect(lastViewport(wrapper)).toEqual({ first: 4, last: 4 });

    await scrollTo(wrapper, 600);
    expect(lastViewport(wrapper)).toEqual({ first: 0, last: -1 });
    expect(wrapper.findAll(".row")).toHaveLength(0);
    wrapper.unmount();
  });
});
