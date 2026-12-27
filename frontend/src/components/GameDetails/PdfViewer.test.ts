import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";
import PdfViewer from "./PdfViewer.vue";

const mocks = vi.hoisted(() => ({
  openPdf: vi.fn(),
  close: vi.fn(),
  restore: vi.fn(),
  setPage: vi.fn(),
  setDocument: vi.fn(),
  listeners: new Map<string, (payload: unknown) => void>(),
  viewer: null as { currentPageNumber: number } | null,
}));

vi.mock("vue-i18n");
vi.mock("@/utils/pdfjs", () => ({
  AnnotationMode: { ENABLE: 1 },
  IMAGES_URL: "/images/",
  FindState: { NOT_FOUND: 1 },
  LinkTarget: { BLANK: 2 },
  EventBus: class {
    on(name: string, listener: (payload: unknown) => void) {
      mocks.listeners.set(name, listener);
    }
    dispatch() {}
  },
  PDFFindController: class {},
  PDFLinkService: class {
    setViewer() {}
    setDocument() {}
  },
  PDFViewer: class {
    currentPageNumber = 1;
    currentScaleValue = "";
    pagesCount = 12;
    constructor() {
      mocks.viewer = this;
    }
    setDocument = mocks.setDocument;
    update() {}
  },
  openPdf: mocks.openPdf,
}));
vi.mock("@/composables/useReadingProgress", () => ({
  useReadingProgress: () => ({
    progress: ref(0),
    restore: mocks.restore,
    setPage: mocks.setPage,
    suppressWhileRestoring: vi.fn(),
  }),
}));

type ResizeCallback = (entries: { contentRect: { width: number } }[]) => void;
let resize: ResizeCallback | undefined;

beforeEach(() => {
  resize = undefined;
  mocks.viewer = null;
  mocks.listeners.clear();
  mocks.restore.mockResolvedValue({ lastPage: null });
  mocks.openPdf.mockReturnValue({
    document: Promise.resolve({ numPages: 12 }),
    close: mocks.close,
  });
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: ResizeCallback) {
        resize = callback;
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});

function mountViewer() {
  return mount(PdfViewer, {
    props: { pdfUrl: "/files/My%20manual.pdf?v=1" },
    global: {
      stubs: {
        PdfPageStrip: true,
        RIcon: true,
        RProgressLinear: true,
        RSpinner: true,
      },
    },
  });
}

async function openViewer() {
  const wrapper = mountViewer();
  await nextTick();
  resize?.([{ contentRect: { width: 640 } }]);
  await flushPromises();
  mocks.listeners.get("pagesinit")?.({});
  await flushPromises();
  return wrapper;
}

describe("PdfViewer", () => {
  it("waits for a laid-out container before loading the document", async () => {
    mountViewer();
    await nextTick();
    resize?.([{ contentRect: { width: 0 } }]);
    expect(mocks.openPdf).not.toHaveBeenCalled();

    resize?.([{ contentRect: { width: 640 } }]);
    resize?.([{ contentRect: { width: 0 } }]);
    resize?.([{ contentRect: { width: 640 } }]);
    expect(mocks.openPdf).toHaveBeenCalledTimes(1);
  });

  it("returns to the saved page", async () => {
    mocks.restore.mockResolvedValue({ lastPage: 7 });

    await openViewer();

    expect(mocks.viewer?.currentPageNumber).toBe(7);
  });

  it("keeps the page the reader turned to while the saved one loads", async () => {
    mocks.restore.mockImplementation(() => {
      mocks.viewer!.currentPageNumber = 3;
      return Promise.resolve({ lastPage: 7 });
    });

    await openViewer();

    expect(mocks.viewer?.currentPageNumber).toBe(3);
    expect(mocks.setPage).toHaveBeenLastCalledWith(3, 12);
  });

  it("goes to a typed page, within the document", async () => {
    const wrapper = await openViewer();
    const input = wrapper.get(".r-pdfv__page-input");

    await input.setValue("5");
    expect(mocks.viewer?.currentPageNumber).toBe(5);

    await input.setValue("99");
    expect(mocks.viewer?.currentPageNumber).toBe(12);
  });

  it("offers the file under its own name", async () => {
    const wrapper = await openViewer();

    expect(wrapper.get("a[download]").attributes("download")).toBe(
      "My manual.pdf",
    );
  });

  it("says so when the document cannot be loaded", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    mocks.openPdf.mockReturnValue({
      document: Promise.reject(new Error("not a PDF")),
      close: mocks.close,
    });

    const wrapper = await openViewer();

    expect(wrapper.text()).toContain("rom.manual-load-failed");
  });

  it("shows a document only up to the page count it can scroll through", async () => {
    mocks.openPdf.mockReturnValue({
      document: Promise.resolve({ numPages: 10_001 }),
      close: mocks.close,
    });

    const wrapper = await openViewer();

    expect(mocks.setDocument).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("rom.manual-too-long");
    expect(wrapper.find("a[download]").exists()).toBe(true);
  });

  it("closes the document with the viewer", async () => {
    const wrapper = await openViewer();

    wrapper.unmount();

    expect(mocks.close).toHaveBeenCalledTimes(1);
  });
});
