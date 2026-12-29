import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import RTable from "./RTable.vue";

const columns = [{ key: "name", label: "Name" }];
const items = [
  { id: 1, name: "Chrono Trigger" },
  { id: 2, name: "Earthbound" },
];

function mountTable() {
  return mount(RTable, { props: { columns, items, itemKey: "id" } });
}

function enteringRows(wrapper: ReturnType<typeof mountTable>) {
  return wrapper.findAll(".r-table__row--enter");
}

describe("RTable entrance", () => {
  beforeEach(() =>
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] }),
  );

  // Re-sorting re-inserts rows, which would replay the animation if the class
  // stayed on.
  it("drops the entrance class once the animation has played", async () => {
    const wrapper = mountTable();
    expect(enteringRows(wrapper)).toHaveLength(2);

    await vi.advanceTimersByTimeAsync(699);
    expect(enteringRows(wrapper)).toHaveLength(2);

    await vi.advanceTimersByTimeAsync(1);
    expect(enteringRows(wrapper)).toHaveLength(0);
  });

  it("does not restart the entrance when the rows change mid-animation", async () => {
    const wrapper = mountTable();
    await vi.advanceTimersByTimeAsync(400);

    await wrapper.setProps({ items: [...items].reverse() });
    await vi.advanceTimersByTimeAsync(300);

    expect(enteringRows(wrapper)).toHaveLength(0);
  });
});

describe("RTable row keys", () => {
  function mountClickable() {
    const wrapper = mount(RTable, {
      props: { columns, items, itemKey: "id", clickableRows: true },
      slots: { "cell.name": '<button class="inner">Edit</button>' },
      attachTo: document.body,
    });
    return { wrapper, row: wrapper.find(".r-table__row") };
  }

  function press(el: Element, key: string) {
    const event = new KeyboardEvent("keydown", {
      key,
      bubbles: true,
      cancelable: true,
    });
    el.dispatchEvent(event);
    return event;
  }

  it.each(["Enter", " "])("leaves %j to a control inside the row", (key) => {
    const { wrapper, row } = mountClickable();

    const event = press(row.find(".inner").element, key);

    expect(event.defaultPrevented).toBe(false);
    expect(wrapper.emitted("row:click")).toBeUndefined();
    wrapper.unmount();
  });

  it.each(["Enter", " "])("clicks the focused row on %j", (key) => {
    const { wrapper, row } = mountClickable();

    const event = press(row.element, key);

    expect(event.defaultPrevented).toBe(true);
    expect(wrapper.emitted("row:click")).toHaveLength(1);
    wrapper.unmount();
  });
});
