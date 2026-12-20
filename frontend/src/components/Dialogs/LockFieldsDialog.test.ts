import { flushPromises, mount } from "@vue/test-utils";
import mitt, { type Emitter } from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Events } from "@/types/emitter";
import LockFieldsDialog from "./LockFieldsDialog.vue";

const { setRomLocks, success, error } = vi.hoisted(() => ({
  setRomLocks: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
}));

vi.mock("vue-i18n");
vi.mock("@/services/api/rom", () => ({ default: { setRomLocks } }));
vi.mock("@/composables/useSnackbar", () => ({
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
  const found = wrapper.findAll("button").find((b) => b.text() === label);
  if (!found) throw new Error(`no ${label} button`);
  return found;
}

describe("LockFieldsDialog", () => {
  beforeEach(() => {
    setRomLocks.mockReset().mockResolvedValue({
      data: { successful_items: 2, failed_ids: [], errors: [] },
    });
    success.mockReset();
    error.mockReset();
  });

  it("locks the picked fields on the selected roms", async () => {
    const wrapper = await open({ romIds: [1, 2] });

    expect(button(wrapper, "rom.lock").attributes("disabled")).toBeDefined();
    await button(wrapper, "common.name").trigger("click");
    await button(wrapper, "rom.summary").trigger("click");
    await button(wrapper, "rom.lock").trigger("click");
    await flushPromises();

    expect(setRomLocks).toHaveBeenCalledWith({
      fields: ["name", "summary"],
      locked: true,
      romIds: [1, 2],
    });
    expect(success).toHaveBeenCalledWith(
      'rom.lock-fields-success:{"n":2}',
      expect.anything(),
    );
  });

  it("unlocks the picked fields on a platform's roms", async () => {
    const wrapper = await open({ platformId: 7 });

    await button(wrapper, "rom.cover").trigger("click");
    await button(wrapper, "rom.unlock").trigger("click");
    await flushPromises();

    expect(setRomLocks).toHaveBeenCalledWith({
      fields: ["url_cover"],
      locked: false,
      platformId: 7,
    });
  });

  it("reports a failed request", async () => {
    setRomLocks.mockRejectedValue(new Error("boom"));
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const wrapper = await open({ romIds: [1] });

    await button(wrapper, "common.name").trigger("click");
    await button(wrapper, "rom.lock").trigger("click");
    await flushPromises();

    expect(error).toHaveBeenCalledWith(
      "rom.lock-fields-failed",
      expect.anything(),
    );
  });
});
