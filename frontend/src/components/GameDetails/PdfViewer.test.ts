import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import PdfViewer from "./PdfViewer.vue";

const mocks = vi.hoisted(() => ({
  getFileProgress: vi.fn(),
  updateFileProgress: vi.fn(),
  error: vi.fn(),
}));

vi.mock("vue-i18n");
vi.mock("@/services/api/rom", () => ({
  default: {
    getFileProgress: mocks.getFileProgress,
    updateFileProgress: mocks.updateFileProgress,
  },
}));
vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: mocks.error }),
}));
vi.mock("@/lib/media/RPdfViewer", () => ({
  RPdfViewer: defineComponent({
    name: "RPdfViewer",
    props: { findStartPage: { type: Function, required: true } },
    emits: ["pageChange", "printFailed"],
    template: "<div><slot name='actions' /></div>",
  }),
}));

beforeEach(() => {
  mocks.getFileProgress.mockResolvedValue({
    data: { progress: 0.5, last_page: 6 },
  });
  mocks.updateFileProgress.mockResolvedValue({});
});

function mountViewer(props: Partial<InstanceType<typeof PdfViewer>["$props"]>) {
  const wrapper = mount(PdfViewer, {
    props: { pdfUrl: "/files/manual.pdf", ...props },
  });
  return { wrapper, viewer: wrapper.getComponent({ name: "RPdfViewer" }) };
}

describe("PdfViewer", () => {
  it("starts at the saved page, and saves the page the reader reaches", async () => {
    const { wrapper, viewer } = mountViewer({ romId: 3, fileId: 9 });
    const findStartPage = viewer.props("findStartPage") as () => unknown;

    expect(await findStartPage()).toBe(6);
    expect(mocks.getFileProgress).toHaveBeenCalledWith({ romId: 3, fileId: 9 });

    viewer.vm.$emit("pageChange", 9, 12);
    wrapper.unmount();
    await flushPromises();
    expect(mocks.updateFileProgress).toHaveBeenCalledExactlyOnceWith({
      romId: 3,
      fileId: 9,
      data: { progress: 0.75, last_page: 9, finished: false },
    });
  });

  it("saves nothing for a document without a file", async () => {
    const { wrapper, viewer } = mountViewer({ romId: 3 });
    const findStartPage = viewer.props("findStartPage") as () => unknown;

    expect(await findStartPage()).toBeNull();
    viewer.vm.$emit("pageChange", 9, 12);
    wrapper.unmount();

    expect(mocks.getFileProgress).not.toHaveBeenCalled();
    expect(mocks.updateFileProgress).not.toHaveBeenCalled();
  });

  it("offers the file's actions only when they are allowed", async () => {
    const { wrapper } = mountViewer({});
    expect(wrapper.findAll("button")).toHaveLength(0);

    await wrapper.setProps({ deletable: true, redownloadable: true });
    await wrapper.get("[aria-label='common.delete']").trigger("click");
    await wrapper.get("[aria-label='rom.redownload']").trigger("click");

    expect(wrapper.emitted("delete")).toHaveLength(1);
    expect(wrapper.emitted("redownload")).toHaveLength(1);
  });

  it("says so when a print fails", () => {
    const { viewer } = mountViewer({});

    viewer.vm.$emit("printFailed");

    expect(mocks.error).toHaveBeenCalledWith("rom.pdf-print-failed");
  });
});
