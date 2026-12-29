import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { Platform } from "@/app/stores/platforms";
import { platformFixture } from "@/app/utils/platform.fixtures";
import SettingsTab from "./SettingsTab.vue";

const { updatePlatform } = vi.hoisted(() => ({
  updatePlatform: vi.fn(),
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({ t: (key: string, fallback?: string) => fallback ?? key }),
}));

vi.mock("@/app/components/shared/asyncMarkdown", () => ({
  AsyncMdEditor: {
    props: { modelValue: { type: String, default: "" } },
    emits: ["update:modelValue"],
    template:
      "<div><textarea :value='modelValue' @input=\"$emit('update:modelValue', $event.target.value)\" /><div contenteditable='true' /></div>",
  },
}));

vi.mock("@/app/services/api/platform", () => ({
  default: { updatePlatform },
}));

vi.mock("@/app/stores/platforms", () => ({
  default: () => ({ update: vi.fn() }),
}));

vi.mock("@/app/stores/galleryRoms", () => ({
  default: () => ({ currentPlatform: null, setCurrentPlatform: vi.fn() }),
}));

vi.mock("@/app/composables/useCan", () => ({
  useCan: () => ({ value: true }),
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: vi.fn(), success: vi.fn(), warning: vi.fn() }),
}));

function platform(overrides: Partial<Platform> = {}): Platform {
  return platformFixture({
    slug: "fds",
    name: "Family Computer Disk System",
    custom_name: "",
    description: null,
    ...overrides,
  });
}

function mountTab(p: Platform, valid = true) {
  return mount(SettingsTab, {
    props: { platform: p },
    global: {
      stubs: {
        RForm: {
          template: "<form><slot /></form>",
          methods: {
            validate: () => Promise.resolve({ valid }),
          },
        },
        RIcon: true,
        RButton: { template: "<button><slot /></button>" },
        RTextField: {
          props: ["modelValue"],
          emits: ["update:modelValue"],
          template:
            "<input :value='modelValue' @input=\"$emit('update:modelValue', $event.target.value)\" />",
        },
      },
    },
  });
}

describe("SettingsTab platform save", () => {
  it("does not stamp custom_name when only the description changed", async () => {
    updatePlatform.mockResolvedValue({ data: platform() });
    const p = platform();
    const wrapper = mountTab(p);

    await wrapper.get("textarea").setValue("Aftermarket dumps only");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(updatePlatform).toHaveBeenCalledTimes(1);
    const arg = updatePlatform.mock.calls[0]![0];
    // The untouched name must go back as the stored value (""), not as the
    // display_name fallback, or the platform gains a custom name it never had.
    expect(arg.platform.custom_name).toBe("");
    expect(arg.description).toBe("Aftermarket dumps only");
  });

  it("omits description when only the name changed", async () => {
    updatePlatform.mockResolvedValue({ data: platform() });
    const p = platform({ description: "Existing text" });
    const wrapper = mountTab(p);

    const inputs = wrapper.findAll("input");
    await inputs[0]!.setValue("FDS (JP only)");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    const arg = updatePlatform.mock.calls[0]![0];
    expect(arg.platform.custom_name).toBe("FDS (JP only)");
    expect(arg.description).toBeUndefined();
  });

  it("does not save when the form is invalid", async () => {
    const wrapper = mountTab(platform(), false);

    await wrapper.findAll("input")[0]!.setValue("");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(updatePlatform).not.toHaveBeenCalled();
  });
});

describe("SettingsTab description editor", () => {
  it("keeps Tab from the editor so it moves focus instead of indenting", () => {
    const wrapper = mountTab(platform());
    const text = wrapper.get("[contenteditable]").element;
    const editorKeys = vi.fn();
    text.addEventListener("keydown", editorKeys);

    const tab = new KeyboardEvent("keydown", {
      key: "Tab",
      bubbles: true,
      cancelable: true,
    });
    text.dispatchEvent(tab);
    expect(editorKeys).not.toHaveBeenCalled();
    expect(tab.defaultPrevented).toBe(false);

    text.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));
    expect(editorKeys).toHaveBeenCalledTimes(1);
  });
});
