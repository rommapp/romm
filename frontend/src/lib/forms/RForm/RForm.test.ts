import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import RForm from "./RForm.vue";

function mountForm() {
  return mount(RForm, {
    slots: {
      default: `<input data-test="field" /><button type="button" data-test="button">Test</button><a href="#" data-test="link">Help</a><div contenteditable="true" data-test="editor"></div>`,
    },
  });
}

describe("RForm Enter-to-submit", () => {
  it("submits on Enter in a field", async () => {
    const wrapper = mountForm();

    await wrapper.get("[data-test='field']").trigger("keydown", {
      key: "Enter",
    });
    await flushPromises();

    expect(wrapper.emitted("submit")).toHaveLength(1);
  });

  it.each(["button", "link", "editor"])(
    "leaves Enter in a %s to that control",
    async (control) => {
      const wrapper = mountForm();

      const event = new KeyboardEvent("keydown", {
        key: "Enter",
        bubbles: true,
        cancelable: true,
      });
      wrapper.get(`[data-test='${control}']`).element.dispatchEvent(event);
      await flushPromises();

      expect(wrapper.emitted("submit")).toBeUndefined();
      expect(event.defaultPrevented).toBe(false);
    },
  );

  it("does not submit when the field already handled Enter", async () => {
    const wrapper = mountForm();
    const field = wrapper.get("[data-test='field']");
    field.element.addEventListener("keydown", (e) => e.preventDefault());

    await field.trigger("keydown", { key: "Enter" });
    await flushPromises();

    expect(wrapper.emitted("submit")).toBeUndefined();
  });
});
