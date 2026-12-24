import { mount } from "@vue/test-utils";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { nextTick } from "vue";
import RVirtualScroller from "./RVirtualScroller.vue";

const ROW_H = 100;
const VIEWPORT_H = 500;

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

const items = Array.from({ length: 50 }, (_, id) => ({ id }));

async function mountList(props: Record<string, unknown> = {}) {
  const wrapper = mount(RVirtualScroller, {
    attachTo: document.body,
    props: {
      items,
      getItemHeight: ROW_H,
      height: VIEWPORT_H,
      overscanLines: 0,
      ...props,
    },
    slots: {
      default: `<template #default="{ index }"><button :data-index="index">{{ index }}</button></template>`,
    },
  });
  await nextTick();
  return wrapper;
}

type List = Awaited<ReturnType<typeof mountList>>;

async function scrollTo(wrapper: List, top: number) {
  wrapper.element.scrollTop = top;
  await wrapper.trigger("scroll");
}

const button = (wrapper: List, index: number) =>
  (wrapper.element as HTMLElement).querySelector<HTMLButtonElement>(
    `[data-index="${index}"]`,
  );

const indexes = (wrapper: List) =>
  wrapper
    .findAll("[data-index]")
    .map((b) => Number(b.attributes("data-index")));

describe("RVirtualScroller kept lines", () => {
  it("keeps the focused line mounted after it scrolls away", async () => {
    const wrapper = await mountList();
    const focused = button(wrapper, 2)!;
    focused.focus();

    await scrollTo(wrapper, 3000);

    expect(button(wrapper, 2)).toBe(focused);
    expect(document.activeElement).toBe(focused);
    expect(indexes(wrapper)).toEqual([2, 30, 31, 32, 33, 34]);
    wrapper.unmount();
  });

  it("follows the focused item when items change and move it to another line", async () => {
    const wrapper = await mountList({
      getItemKey: (item: { id: number }) => item.id,
    });
    const focused = button(wrapper, 2)!;
    focused.focus();
    await scrollTo(wrapper, 3000);

    const inserted = Array.from({ length: 10 }, (_, i) => ({ id: 100 + i }));
    await wrapper.setProps({ items: [...inserted, ...items] });

    expect(focused.isConnected).toBe(true);
    expect(document.activeElement).toBe(focused);
    wrapper.unmount();
  });

  it("keeps the same element when the line scrolls back", async () => {
    const wrapper = await mountList();
    const focused = button(wrapper, 2)!;
    focused.focus();
    await scrollTo(wrapper, 3000);

    await scrollTo(wrapper, 0);

    expect(button(wrapper, 2)).toBe(focused);
    expect(document.activeElement).toBe(focused);
    wrapper.unmount();
  });

  it("lets the line go once focus moves out of the list", async () => {
    const outside = document.body.appendChild(document.createElement("button"));
    const wrapper = await mountList();
    button(wrapper, 2)!.focus();
    await scrollTo(wrapper, 3000);

    outside.focus();
    await nextTick();

    expect(button(wrapper, 2)).toBeNull();
    wrapper.unmount();
    outside.remove();
  });

  it("keeps the line while the page itself loses focus", async () => {
    const wrapper = await mountList();
    button(wrapper, 2)!.focus();
    await scrollTo(wrapper, 3000);

    button(wrapper, 2)!.blur();
    await nextTick();

    expect(button(wrapper, 2)).not.toBeNull();
    wrapper.unmount();
  });

  it("mounts the keepMounted item's line after the window", async () => {
    const wrapper = await mountList({ keepMounted: 40 });

    expect(indexes(wrapper)).toEqual([0, 1, 2, 3, 4, 40]);
    wrapper.unmount();
  });

  it("mounts the keepMounted item's line before the window", async () => {
    const wrapper = await mountList({ keepMounted: 0 });

    await scrollTo(wrapper, 3000);

    expect(indexes(wrapper)).toEqual([0, 30, 31, 32, 33, 34]);
    wrapper.unmount();
  });

  it("ignores a keepMounted index past the end", async () => {
    const wrapper = await mountList({ keepMounted: 50 });

    expect(indexes(wrapper)).toEqual([0, 1, 2, 3, 4]);
    wrapper.unmount();
  });

  it("leaves kept lines out of the rendered range", async () => {
    const wrapper = await mountList({ keepMounted: 40 });

    expect(wrapper.emitted("update:renderedRange")?.at(-1)?.[0]).toEqual({
      first: 0,
      last: 4,
    });
    wrapper.unmount();
  });

  it("keeps a whole line of a grid", async () => {
    const wrapper = await mountList({ perLine: 2, keepMounted: 41 });

    expect(indexes(wrapper).slice(-2)).toEqual([40, 41]);
    wrapper.unmount();
  });

  it("boxes a kept line in its section, under its header", async () => {
    const wrapper = await mountList({
      items: items.slice(0, 12),
      perLine: 2,
      sections: [{ start: 0 }, { start: 4 }, { start: 9 }],
      keepMounted: 10,
    });

    const last = wrapper.findAll(".r-virtual-scroller__section").at(-1)!;
    expect(
      last.findAll("[data-index]").map((b) => b.attributes("data-index")),
    ).toEqual(["9", "10", "11"]);
    wrapper.unmount();
  });
});
