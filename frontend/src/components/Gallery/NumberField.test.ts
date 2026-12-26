import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import NumberField from "./NumberField.vue";

function mountField(modelValue: number | null = null) {
  const wrapper = mount(NumberField, {
    props: { modelValue, label: "Minimum", icon: "mdi-star-outline", max: 100 },
  });
  return { wrapper, input: wrapper.find("input") };
}

describe("NumberField", () => {
  it("accepts either decimal separator", async () => {
    const { wrapper, input } = mountField();

    await input.setValue("79.5");
    await input.setValue("80,5");

    expect(wrapper.emitted("update:modelValue")).toEqual([[79.5], [80.5]]);
  });

  it("clears the bound when emptied", async () => {
    const { wrapper, input } = mountField(80);

    await input.setValue("");

    expect(wrapper.emitted("update:modelValue")).toEqual([[null]]);
  });

  it("ignores a number out of range and text, then restores the applied one", async () => {
    const { wrapper, input } = mountField(80);

    for (const raw of ["101", "-1", "abc"]) await input.setValue(raw);
    await input.trigger("blur");

    expect(wrapper.emitted("update:modelValue")).toBeUndefined();
    expect(input.element.value).toBe("80");
  });
});
