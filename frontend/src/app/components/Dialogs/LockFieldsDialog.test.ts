import { flushPromises, mount } from "@vue/test-utils";
import mitt, { type Emitter } from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Events } from "@/app/types/emitter";
import LockFieldsDialog from "./LockFieldsDialog.vue";

const { getRomLocksSummary, setRomLocks, success, error } = vi.hoisted(() => ({
  getRomLocksSummary: vi.fn(),
  setRomLocks: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
}));

vi.mock("vue-i18n");
vi.mock("@/app/services/api/rom", () => ({
  default: { getRomLocksSummary, setRomLocks },
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success, error }),
}));

const RDialog = {
  props: { modelValue: { type: Boolean, default: false } },
  template: `<div v-if="modelValue"><slot name="content" /><slot name="footer" /></div>`,
};
const RButton = {
  props: {
    prependIcon: { type: String, default: "" },
    active: { type: Boolean, default: undefined },
    disabled: { type: Boolean, default: false },
  },
  emits: ["click"],
  template: `<button type="button" :data-prepend="prependIcon" :aria-pressed="active" :disabled="disabled" @click="$emit('click')"><slot /></button>`,
};

async function open(target: Events["showLockFieldsDialog"]) {
  const emitter: Emitter<Events> = mitt<Events>();
  const wrapper = mount(LockFieldsDialog, {
    global: { provide: { emitter }, stubs: { RDialog, RButton } },
  });
  emitter.emit("showLockFieldsDialog", target);
  await flushPromises();
  return wrapper;
}

function button(wrapper: Awaited<ReturnType<typeof open>>, label: string) {
  const found = wrapper
    .findAll("button")
    .find((b) => b.text().split(/\s+/)[0] === label);
  if (!found) throw new Error(`no ${label} button`);
  return found;
}

function summary(total: number, locked: Record<string, number> = {}) {
  return {
    data: {
      total,
      locked: {
        name: 0,
        summary: 0,
        url_cover: 0,
        url_screenshots: 0,
        url_manual: 0,
        ...locked,
      },
    },
  };
}

describe("LockFieldsDialog", () => {
  beforeEach(() => {
    getRomLocksSummary.mockReset().mockResolvedValue(summary(2));
    setRomLocks.mockReset().mockResolvedValue({
      data: { successful_items: 2, failed_ids: [], errors: [] },
    });
    success.mockReset();
    error.mockReset();
  });

  it("shows how far each field is locked across the games", async () => {
    getRomLocksSummary.mockResolvedValue(summary(3, { name: 3, url_cover: 2 }));
    const wrapper = await open({ romIds: [1, 2, 3] });

    expect(getRomLocksSummary).toHaveBeenCalledWith({ romIds: [1, 2, 3] });
    expect(button(wrapper, "common.name").attributes("data-prepend")).toBe(
      "mdi-lock",
    );
    expect(button(wrapper, "rom.summary").attributes("data-prepend")).toBe(
      "mdi-lock-open-variant-outline",
    );
    const cover = button(wrapper, "rom.cover");
    expect(cover.attributes("data-prepend")).toBe("mdi-lock-minus-outline");
    expect(cover.text()).toContain("2/3");
  });

  it("locks the fields the user turns on", async () => {
    const wrapper = await open({ romIds: [1, 2] });

    expect(button(wrapper, "common.save").attributes("disabled")).toBeDefined();
    await button(wrapper, "common.name").trigger("click");
    await button(wrapper, "rom.summary").trigger("click");
    await button(wrapper, "common.save").trigger("click");
    await flushPromises();

    expect(setRomLocks).toHaveBeenCalledTimes(1);
    expect(setRomLocks).toHaveBeenCalledWith({
      fields: ["name", "summary"],
      locked: true,
      romIds: [1, 2],
    });
    expect(success).toHaveBeenCalledWith(
      'rom.locked-fields-updated:{"n":2}',
      expect.anything(),
    );
  });

  it("locks and unlocks in one save on a platform", async () => {
    getRomLocksSummary.mockResolvedValue(summary(2, { url_cover: 2 }));
    const wrapper = await open({ platformId: 7 });

    await button(wrapper, "rom.cover").trigger("click");
    await button(wrapper, "common.name").trigger("click");
    await button(wrapper, "common.save").trigger("click");
    await flushPromises();

    expect(setRomLocks.mock.calls).toEqual([
      [{ fields: ["name"], locked: true, platformId: 7 }],
      [{ fields: ["url_cover"], locked: false, platformId: 7 }],
    ]);
  });

  it("cycles a partly locked field back to unchanged", async () => {
    getRomLocksSummary.mockResolvedValue(summary(3, { name: 1 }));
    const wrapper = await open({ romIds: [1, 2, 3] });
    const icon = () =>
      button(wrapper, "common.name").attributes("data-prepend");

    await button(wrapper, "common.name").trigger("click");
    expect(icon()).toBe("mdi-lock");
    await button(wrapper, "common.name").trigger("click");
    expect(icon()).toBe("mdi-lock-open-variant-outline");
    await button(wrapper, "common.name").trigger("click");
    expect(icon()).toBe("mdi-lock-minus-outline");
    expect(button(wrapper, "common.save").attributes("disabled")).toBeDefined();
  });

  it("reports a failed save and reloads the stored locks", async () => {
    setRomLocks.mockRejectedValue(new Error("boom"));
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const wrapper = await open({ romIds: [1] });

    await button(wrapper, "common.name").trigger("click");
    await button(wrapper, "common.save").trigger("click");
    await flushPromises();

    expect(error).toHaveBeenCalledWith(
      "rom.lock-fields-failed",
      expect.anything(),
    );
    expect(getRomLocksSummary).toHaveBeenCalledTimes(2);
  });

  it("closes when the stored locks cannot be read", async () => {
    getRomLocksSummary.mockRejectedValue(new Error("boom"));
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const wrapper = await open({ romIds: [1] });

    expect(error).toHaveBeenCalled();
    expect(wrapper.findAll("button")).toHaveLength(0);
  });
});
