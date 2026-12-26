import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import YearField from "./YearField.vue";

function mountField(modelValue: number | null = null) {
  const wrapper = mount(YearField, { props: { modelValue, label: "From" } });
  return { wrapper, input: wrapper.find("input") };
}

describe("YearField", () => {
  it("emits once the year is complete", async () => {
    const { wrapper, input } = mountField();

    await input.setValue("199");
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();

    await input.setValue("1995");
    expect(wrapper.emitted("update:modelValue")).toEqual([[1995]]);
  });

  it("clears the bound when emptied", async () => {
    const { wrapper, input } = mountField(1995);

    await input.setValue("");

    expect(wrapper.emitted("update:modelValue")).toEqual([[null]]);
  });

  it("goes back to the applied year when left incomplete", async () => {
    const { input } = mountField(1995);

    await input.setValue("19");
    await input.trigger("blur");

    expect(input.element.value).toBe("1995");
  });
});
