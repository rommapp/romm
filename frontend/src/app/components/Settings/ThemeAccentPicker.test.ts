import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ThemeAccentPicker from "@/app/components/Settings/ThemeAccentPicker.vue";
import { themeAccents } from "@/app/tokens";
import { applyThemeAccent } from "@/app/utils/themePalette";
import i18n from "@/locales";

const render = (
  modelValue: string,
  onUpdate: (value: string) => void = vi.fn(),
) =>
  mount(ThemeAccentPicker, {
    props: { modelValue, "onUpdate:modelValue": onUpdate },
    global: { plugins: [i18n] },
  });
const primary = () =>
  document.documentElement.style.getPropertyValue("--r-color-brand-primary");

async function pick(
  wrapper: ReturnType<typeof render>,
  color: string,
  ...events: ("input" | "change")[]
) {
  const input = wrapper.find<HTMLInputElement>('input[type="color"]');
  input.element.value = color;
  for (const event of events) await input.trigger(event);
}

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  applyThemeAccent("");
  vi.useRealTimers();
});

describe("ThemeAccentPicker", () => {
  it("marks the stored preset regardless of letter case", () => {
    const wrapper = render(themeAccents.blue.toUpperCase());
    expect(wrapper.findAll('[aria-pressed="true"]')).toHaveLength(1);
  });

  it("falls back to the default for an invalid stored value", () => {
    const wrapper = render("nope");
    expect(wrapper.find("button").attributes("aria-pressed")).toBe("true");
  });

  it("previews while dragging and saves only on commit", async () => {
    const wrapper = render("");
    await pick(wrapper, "#123456", "input");
    expect(primary()).not.toBe("");
    vi.runAllTimers();
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();

    await pick(wrapper, "#123456", "change");
    vi.runAllTimers();
    expect(wrapper.emitted("update:modelValue")).toEqual([["#123456"]]);
  });

  it("follows the picked color before it is saved", async () => {
    const wrapper = render("");
    const dot = () => wrapper.get("label .theme-accent__dot");
    for (const color of ["#123456", "#654321"]) {
      await pick(wrapper, color, "input");
      expect(dot().attributes("style")).toContain(color);
      expect(wrapper.find('[aria-pressed="true"]').exists()).toBe(false);
      expect(
        wrapper.get<HTMLInputElement>('input[type="color"]').element.value,
      ).toBe(color);
    }
  });

  it("saves once when every drag step commits", async () => {
    const wrapper = render("");
    await pick(wrapper, "#123456", "input", "change");
    await pick(wrapper, "#654321", "input", "change");
    vi.runAllTimers();
    expect(wrapper.emitted("update:modelValue")).toEqual([["#654321"]]);
  });

  it("keeps the default when the picker closes on its starting color", async () => {
    const wrapper = render("");
    const input = wrapper.find<HTMLInputElement>('input[type="color"]');
    const start = input.element.value;
    await pick(wrapper, "#123456", "input");
    await pick(wrapper, start, "input", "change");
    vi.runAllTimers();
    expect(primary()).toBe("");
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();
  });

  it("drops a preview when the current preset is clicked", async () => {
    const wrapper = render("");
    await pick(wrapper, "#123456", "input");
    await wrapper.find("button").trigger("click");
    expect(primary()).toBe("");
  });

  it("drops an uncommitted preview on unmount", async () => {
    const wrapper = render("");
    await pick(wrapper, "#123456", "input");
    wrapper.unmount();
    expect(primary()).toBe("");
  });

  it("saves a settling color on unmount", async () => {
    const onUpdate = vi.fn();
    const wrapper = render("", onUpdate);
    await pick(wrapper, "#123456", "input", "change");
    wrapper.unmount();
    expect(onUpdate.mock.calls).toEqual([["#123456"]]);
  });
});
