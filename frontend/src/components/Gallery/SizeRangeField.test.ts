import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { RSegmentedControl } from "@/lib";
import SizeRangeField from "./SizeRangeField.vue";

vi.mock("vue-i18n");

const MB = 1024 ** 2;
const GB = 1024 ** 3;

function mountField(min: number | null, max: number | null) {
  const wrapper = mount(SizeRangeField, {
    props: {
      min,
      max,
      "onUpdate:min": (value: number | null) =>
        wrapper.setProps({ min: value }),
      "onUpdate:max": (value: number | null) =>
        wrapper.setProps({ max: value }),
    },
  });
  const values = () =>
    wrapper.findAll("input").map((input) => input.element.value);
  return { wrapper, values };
}

describe("SizeRangeField", () => {
  it("holds the typed size in bytes, starting in MB", async () => {
    const { wrapper } = mountField(null, null);

    await wrapper.findAll("input")[1]!.setValue("949");

    expect(wrapper.props("max")).toBe(949 * MB);
    expect(wrapper.props("min")).toBeNull();
  });

  it("opens in the unit that suits the applied size", () => {
    expect(mountField(null, 4 * GB).values()).toEqual(["", "4"]);
    expect(mountField(200 * MB, 900 * MB).values()).toEqual(["200", "900"]);
  });

  it("shows a minimum far below the maximum's unit", () => {
    const { values } = mountField(40 * 1024, 4 * GB);

    expect(Number(values()[0])).toBeGreaterThan(0);
    expect(values()[1]).toBe("4");
  });

  it("keeps the typed numbers when the unit changes", async () => {
    const { wrapper, values } = mountField(null, 4 * MB);

    await wrapper
      .findComponent(RSegmentedControl)
      .vm.$emit("update:modelValue", "GB");

    expect(values()).toEqual(["", "4"]);
    expect(wrapper.props("max")).toBe(4 * GB);
    expect(wrapper.props("min")).toBeNull();
  });
});
