import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { parseYear } from "@/app/components/Gallery/releaseYears";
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

  describe("with a year parser", () => {
    function mountYear(modelValue: number | null = null) {
      const wrapper = mount(NumberField, {
        props: {
          modelValue,
          label: "From",
          icon: "mdi-calendar-outline",
          parse: parseYear,
          inputmode: "numeric",
          maxlength: 4,
        },
      });
      return { wrapper, input: wrapper.find("input") };
    }

    it("emits once the year is complete", async () => {
      const { wrapper, input } = mountYear();

      await input.setValue("199");
      expect(wrapper.emitted("update:modelValue")).toBeUndefined();

      await input.setValue("1995");
      expect(wrapper.emitted("update:modelValue")).toEqual([[1995]]);
    });

    it("goes back to the applied year when left incomplete", async () => {
      const { input } = mountYear(1995);

      await input.setValue("19");
      await input.trigger("blur");

      expect(input.element.value).toBe("1995");
    });

    it("sets the keypad and length limit on the input", () => {
      const { input } = mountYear();

      expect(input.attributes("inputmode")).toBe("numeric");
      expect(input.attributes("maxlength")).toBe("4");
    });
  });
});
