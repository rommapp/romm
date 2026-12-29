import { flushPromises, mount } from "@vue/test-utils";
import mitt from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { type Component, defineComponent, ref } from "vue";
import { useEmitterEvent } from "@/app/composables/useEmitterEvent";
import type { Events } from "@/app/types/emitter";
import LazyDialog from "./LazyDialog.vue";

const { snackbarError } = vi.hoisted(() => ({ snackbarError: vi.fn() }));

vi.mock("vue-i18n");
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: snackbarError }),
}));

const opened = vi.fn();
const Dialog = defineComponent({
  setup() {
    const url = ref("");
    useEmitterEvent("showCopyDownloadLinkDialog", (payload) => {
      opened(payload);
      url.value = payload;
    });
    return { url };
  },
  template: `<p>{{ url }}</p>`,
});

function setup(load: () => Promise<{ default: Component }>) {
  const emitter = mitt<Events>();
  const wrapper = mount(LazyDialog, {
    props: { load, events: ["showCopyDownloadLinkDialog"] },
    global: { provide: { emitter } },
  });
  const open = (url: string) => emitter.emit("showCopyDownloadLinkDialog", url);
  return { wrapper, open };
}

describe("LazyDialog", () => {
  beforeEach(() => {
    opened.mockClear();
    snackbarError.mockClear();
  });

  it("loads the dialog on the first event and opens it with that payload", async () => {
    const load = vi.fn(() => Promise.resolve({ default: Dialog }));
    const { wrapper, open } = setup(load);
    expect(load).not.toHaveBeenCalled();

    open("/a");
    await flushPromises();

    expect(wrapper.text()).toBe("/a");
    expect(opened).toHaveBeenCalledExactlyOnceWith("/a");
  });

  it("leaves later events to the dialog", async () => {
    const load = vi.fn(() => Promise.resolve({ default: Dialog }));
    const { wrapper, open } = setup(load);
    open("/a");
    await flushPromises();

    open("/b");
    await flushPromises();

    expect(wrapper.text()).toBe("/b");
    expect(opened).toHaveBeenCalledTimes(2);
    expect(load).toHaveBeenCalledOnce();
  });

  it("opens once, on the last request, when clicked again while loading", async () => {
    let arrive = () => {};
    const load = vi.fn(
      () =>
        new Promise<{ default: Component }>((resolve) => {
          arrive = () => resolve({ default: Dialog });
        }),
    );
    const { open } = setup(load);
    open("/a");
    open("/b");
    arrive();
    await flushPromises();

    expect(load).toHaveBeenCalledOnce();
    expect(opened).toHaveBeenCalledExactlyOnceWith("/b");
  });

  it("reports a failed load and tries again on the next event", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const load = vi
      .fn(() => Promise.resolve({ default: Dialog as Component }))
      .mockRejectedValueOnce(new Error("offline"));
    const { wrapper, open } = setup(load);

    open("/a");
    await flushPromises();
    expect(snackbarError).toHaveBeenCalledExactlyOnceWith(
      "common.dialog-load-failed",
    );

    open("/a");
    await flushPromises();
    expect(wrapper.text()).toBe("/a");
  });
});
