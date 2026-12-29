import { describe, expect, it, vi } from "vitest";
import { openPdf } from "./pdfjs";

const mocks = vi.hoisted(() => ({
  worker: null as EventTarget | null,
  task: { promise: new Promise(() => undefined), destroy: vi.fn() },
}));

vi.mock("pdfjs-dist/legacy/build/pdf.mjs", () => ({
  AnnotationMode: {},
  PasswordResponses: {},
  PDFWorker: { create: () => ({ destroy: vi.fn() }) },
  getDocument: () => mocks.task,
}));
vi.mock("pdfjs-dist/legacy/web/pdf_viewer.mjs", () => ({
  EventBus: null,
  FindState: null,
  LinkTarget: null,
  PDFFindController: null,
  PDFLinkService: null,
  PDFViewer: null,
}));
vi.mock("pdfjs-dist/legacy/build/pdf.worker.mjs?worker", () => ({
  default: class extends EventTarget {
    constructor() {
      super();
      mocks.worker = this;
    }
  },
}));

describe("openPdf", () => {
  it("fails when its worker cannot start", async () => {
    const { document } = openPdf("/manual.pdf", "/pdfjs", vi.fn());

    mocks.worker?.dispatchEvent(new Event("error"));

    await expect(document).rejects.toThrow("The PDF.js worker did not start");
  });
});
