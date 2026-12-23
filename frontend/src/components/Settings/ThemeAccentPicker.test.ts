import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";
import ThemeAccentPicker from "@/components/Settings/ThemeAccentPicker.vue";
import i18n from "@/locales";
import { themeAccents } from "@/tokens";
import { applyThemeAccent } from "@/utils/themePalette";

const render = (modelValue: string) =>
  mount(ThemeAccentPicker, {
    props: { modelValue },
    global: { plugins: [i18n] },
  });
const primary = () =>
  document.documentElement.style.getPropertyValue("--r-color-brand-primary");

afterEach(() => applyThemeAccent(""));

describe("ThemeAccentPicker", () => {
  it("marks the stored preset whatever its case", () => {
    const wrapper = render(themeAccents.blue.toUpperCase());
    expect(wrapper.findAll('[aria-pressed="true"]')).toHaveLength(1);
  });

  it("falls back to the default for an invalid stored value", () => {
    const wrapper = render("nope");
    expect(wrapper.find("button").attributes("aria-pressed")).toBe("true");
  });

  it("previews while dragging and saves only on commit", async () => {
    const wrapper = render("");
    const input = wrapper.find<HTMLInputElement>('input[type="color"]');
    input.element.value = "#123456";
    await input.trigger("input");
    expect(primary()).not.toBe("");
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();

    await input.trigger("change");
    expect(wrapper.emitted("update:modelValue")).toEqual([["#123456"]]);
  });

  it("drops an uncommitted preview on unmount", async () => {
    const wrapper = render("");
    const input = wrapper.find<HTMLInputElement>('input[type="color"]');
    input.element.value = "#123456";
    await input.trigger("input");
    wrapper.unmount();
    expect(primary()).toBe("");
  });
});
