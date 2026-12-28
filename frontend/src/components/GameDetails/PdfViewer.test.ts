import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";
import { hasOpenEscapable } from "@/lib/overlays/RDialog/escapeStack";
import type { AskPdfPassword } from "@/utils/pdfjs";
import PdfPasswordDialog from "./PdfPasswordDialog.vue";
import PdfViewer from "./PdfViewer.vue";

const mocks = vi.hoisted(() => ({
  openPdf:
    vi.fn<
      (
        url: string,
        askPassword: AskPdfPassword,
      ) => { document: Promise<{ numPages: number }>; close: () => void }
    >(),
  close: vi.fn(),
  restore: vi.fn(),
  setPage: vi.fn(),
  setDocument: vi.fn(),
  printPdf: vi.fn(),
  update: vi.fn(),
  updateScale: vi.fn(),
  listeners: new Map<string, (payload: unknown) => void>(),
  viewer: null as {
    currentPageNumber: number;
    currentScaleValue: string;
  } | null,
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
    currentScaleValue = "";
    pagesCount = 12;
    // PDF.js reports a turned page through its bus.
    #page = 1;
    get currentPageNumber() {
      return this.#page;
    }
    set currentPageNumber(pageNumber: number) {
      this.#page = pageNumber;
      mocks.listeners.get("pagechanging")?.({ pageNumber });
    }
    constructor() {
      mocks.viewer = this;
    }
    pdfDocument: unknown = null;
    setDocument(document: unknown) {
      this.pdfDocument = document;
      mocks.setDocument(document);
    }
    update = mocks.update;
    updateScale = mocks.updateScale;
  },
  openPdf: mocks.openPdf,
}));
vi.mock("@/utils/printPdf", () => ({ printPdf: mocks.printPdf }));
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
        PdfPasswordDialog: true,
        RIcon: true,
        RProgressLinear: true,
        RSpinner: true,
      },
    },
  });
}

/** Mount the viewer and lay it out, which starts loading the document. */
async function mountOnScreen() {
  const wrapper = mountViewer();
  await nextTick();
  resize?.([{ contentRect: { width: 640 } }]);
  await flushPromises();
  return wrapper;
}

async function openViewer() {
  const wrapper = await mountOnScreen();
  mocks.listeners.get("pagesinit")?.({});
  mocks.listeners.get("pagesloaded")?.({});
  await flushPromises();
  return wrapper;
}

describe("PdfViewer", () => {
  it("shows the page count once PDF.js can turn pages", async () => {
    const wrapper = await mountOnScreen();
    expect(mocks.setDocument).toHaveBeenCalled();
    expect(wrapper.find(".r-pdfv__page-total").text()).toBe("/ 0");

    mocks.listeners.get("pagesinit")?.({});
    await nextTick();
    expect(wrapper.find(".r-pdfv__page-total").text()).toBe("/ 12");
  });

  it("records the current position before it fits the pages again", async () => {
    await openViewer();
    const calls: string[] = [];
    mocks.update.mockImplementation(() => calls.push("update"));
    Object.defineProperty(mocks.viewer, "currentScaleValue", {
      get: () => "auto",
      set: () => calls.push("fit"),
    });

    resize?.([{ contentRect: { width: 400 } }]);
    await new Promise(requestAnimationFrame);

    expect(calls).toEqual(["update", "fit", "update"]);
  });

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

  it("returns to the saved page only once the pages are sized and on screen", async () => {
    mocks.restore.mockResolvedValue({ lastPage: 7 });
    await mountOnScreen();
    mocks.listeners.get("pagesinit")?.({});
    await flushPromises();
    expect(mocks.viewer?.currentPageNumber).toBe(1);

    resize?.([{ contentRect: { width: 0 } }]);
    mocks.listeners.get("pagesloaded")?.({});
    await flushPromises();
    expect(mocks.viewer?.currentPageNumber).toBe(1);
    expect(mocks.setPage).not.toHaveBeenCalled();

    resize?.([{ contentRect: { width: 640 } }]);
    await flushPromises();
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

  // Sizes the pages' scroll area, which happy-dom leaves at zero.
  function pagesOf(wrapper: Awaited<ReturnType<typeof openViewer>>, end = 100) {
    const pages = wrapper.get<HTMLElement>(".r-pdfv__pages");
    pages.element.scrollBy = (options?: ScrollToOptions | number) => {
      const { top = 0 } = options as ScrollToOptions;
      const at = pages.element.scrollTop + top;
      pages.element.scrollTop = Math.min(end, Math.max(0, at));
    };
    return pages;
  }

  function press(target: Element, key: string): boolean {
    const event = new KeyboardEvent("keydown", {
      key,
      bubbles: true,
      cancelable: true,
    });
    target.dispatchEvent(event);
    return event.defaultPrevented;
  }

  it("scrolls with up and down, and lets the key go at the ends", async () => {
    const { element } = pagesOf(await openViewer());

    expect(press(element, "ArrowUp")).toBe(false);
    expect(press(element, "ArrowDown")).toBe(true);
    expect(element.scrollTop).toBeGreaterThan(0);
    expect(press(element, "ArrowDown")).toBe(true);
    expect(press(element, "ArrowDown")).toBe(false);
  });

  it("turns pages with left and right, and lets the key go at the ends", async () => {
    const { element } = pagesOf(await openViewer());

    expect(press(element, "ArrowLeft")).toBe(false);
    expect(press(element, "ArrowRight")).toBe(true);
    expect(mocks.viewer?.currentPageNumber).toBe(2);

    mocks.viewer!.currentPageNumber = 12;
    expect(press(element, "ArrowRight")).toBe(false);
  });

  it("zooms around the pointer, one step per ten pixels of a pinch", async () => {
    const { element } = pagesOf(await openViewer());
    vi.spyOn(element, "getBoundingClientRect").mockReturnValue(
      new DOMRect(200, 100, 640, 480),
    );
    const pinch = () =>
      element.dispatchEvent(
        // happy-dom's WheelEvent takes no modifier key or position.
        Object.assign(new WheelEvent("wheel", { deltaY: -4 }), {
          ctrlKey: true,
          clientX: 300,
          clientY: 150,
        }),
      );

    pinch();
    pinch();
    expect(mocks.updateScale).not.toHaveBeenCalled();
    pinch();
    expect(mocks.updateScale).toHaveBeenCalledExactlyOnceWith({
      steps: 1,
      origin: [100, 50],
    });
  });

  it("keeps the focus in the pages after a followed link", async () => {
    const { element } = pagesOf(await openViewer());
    document.body.append(element);
    const div = document.createElement("div");
    div.tabIndex = 0;
    element.append(div);
    div.focus();

    mocks.listeners.get("textlayerrendered")?.({
      source: { textLayer: { div } },
    });

    expect(document.activeElement).toBe(element);
    element.remove();
  });

  it("leaves copying to the browser where the Clipboard API is missing", async () => {
    const markerAfterOpening = async (isSecureContext: boolean) => {
      vi.stubGlobal("isSecureContext", isSecureContext);
      const wrapper = await mountOnScreen();
      const marker = document.createElement("div");
      marker.id = "hiddenCopyElement";
      wrapper.get(".r-pdfv__pages").element.append(marker);
      mocks.listeners.get("pagesinit")?.({});
      return wrapper.find("#hiddenCopyElement").exists();
    };

    expect(await markerAfterOpening(true)).toBe(true);
    expect(await markerAfterOpening(false)).toBe(false);
  });

  it("adds no Tab stop for the text of a page", async () => {
    await openViewer();
    const div = document.createElement("div");
    div.tabIndex = 0;

    mocks.listeners.get("textlayerrendered")?.({
      source: { textLayer: { div } },
    });

    expect(div.hasAttribute("tabindex")).toBe(false);
  });

  it("keeps the arrows free while searching, and closes it with Escape", async () => {
    const wrapper = await openViewer();
    await wrapper.get("[aria-label='common.search']").trigger("click");
    const input = wrapper.get(".r-pdfv__find-input").element;
    expect(hasOpenEscapable()).toBe(false);

    expect(press(input, "Escape")).toBe(true);
    await nextTick();

    expect(wrapper.find(".r-pdfv__find").exists()).toBe(false);
    expect(press(wrapper.element, "Escape")).toBe(false);
  });

  it("counts the pages while printing, and stops when asked", async () => {
    let signal: AbortSignal | undefined;
    mocks.printPdf.mockImplementation(
      (_pdf, onPage: (drawn: number) => void, stop: AbortSignal) => {
        signal = stop;
        onPage(4);
        return new Promise<void>((resolve) =>
          stop.addEventListener("abort", () => resolve()),
        );
      },
    );
    const wrapper = await openViewer();

    await wrapper.get("[aria-label='common.print']").trigger("click");
    expect(wrapper.text()).toContain("4 / 12");

    await wrapper.get("[aria-label='common.cancel']").trigger("click");
    await flushPromises();
    expect(signal?.aborted).toBe(true);
    expect(wrapper.find("[aria-label='common.print']").exists()).toBe(true);
  });

  it("stops printing when the viewer goes away", async () => {
    mocks.printPdf.mockReturnValue(new Promise(() => undefined));
    const wrapper = await openViewer();
    await wrapper.get("[aria-label='common.print']").trigger("click");

    wrapper.unmount();

    expect((mocks.printPdf.mock.lastCall![2] as AbortSignal).aborted).toBe(
      true,
    );
  });

  it("offers the file under its own name", async () => {
    const wrapper = await openViewer();

    expect(wrapper.get("a[download]").attributes("download")).toBe(
      "My manual.pdf",
    );
  });

  it("asks for the password of a protected document until one opens it", async () => {
    let open: ((document: { numPages: number }) => void) | undefined;
    mocks.openPdf.mockReturnValue({
      document: new Promise((resolve) => {
        open = resolve;
      }),
      close: mocks.close,
    });
    const wrapper = await openViewer();
    const ask = mocks.openPdf.mock.calls[0]![1];
    const dialog = wrapper.getComponent(PdfPasswordDialog);
    const tried = vi.fn();

    ask(tried, false);
    await nextTick();
    expect(dialog.props()).toMatchObject({ modelValue: true, wrong: false });

    dialog.vm.$emit("submit", "first");
    ask(tried, true);
    await nextTick();
    expect(tried).toHaveBeenLastCalledWith("first");
    expect(dialog.props()).toMatchObject({ modelValue: true, wrong: true });

    dialog.vm.$emit("submit", "second");
    open?.({ numPages: 3 });
    await flushPromises();
    expect(dialog.props("modelValue")).toBe(false);
    expect(wrapper.text()).not.toContain("rom.pdf-password-needed");
  });

  it("offers to ask again after the password was cancelled", async () => {
    mocks.openPdf.mockReturnValue({
      document: new Promise(() => undefined),
      close: mocks.close,
    });
    const wrapper = await openViewer();
    const ask = mocks.openPdf.mock.calls[0]![1];
    const dialog = wrapper.getComponent(PdfPasswordDialog);
    ask(vi.fn(), false);
    await nextTick();

    dialog.vm.$emit("update:modelValue", false);
    await nextTick();
    expect(wrapper.text()).toContain("rom.pdf-password-needed");

    await wrapper.get(".r-pdfv__overlay button").trigger("click");
    expect(dialog.props("modelValue")).toBe(true);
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
