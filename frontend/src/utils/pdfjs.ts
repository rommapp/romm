// Sets up PDF.js: the legacy build (for browsers a few years old), one worker
// per document, and the runtime files scripts/pdfjsAssets.ts ships.
import {
  AnnotationMode,
  getDocument,
  PDFWorker,
  type PDFDocumentProxy,
} from "pdfjs-dist/legacy/build/pdf.mjs";
import PdfjsWorker from "pdfjs-dist/legacy/build/pdf.worker.mjs?worker";

// Reads the library above from a global as it loads, so it has to come second.
export {
  EventBus,
  FindState,
  LinkTarget,
  PDFFindController,
  PDFLinkService,
  PDFViewer,
} from "pdfjs-dist/legacy/web/pdf_viewer.mjs";

const ASSETS = "/assets/pdfjs";

/** Icons of the notes a document carries. */
export const IMAGES_URL = `${ASSETS}/images/`;

export { AnnotationMode };
export type { PDFDocumentProxy };
export type { PDFPageView } from "pdfjs-dist/legacy/web/pdf_viewer.mjs";

export interface OpenPdf {
  document: Promise<PDFDocumentProxy>;
  /** Stop loading or drop the document, and end its worker. */
  close: () => void;
}

export function openPdf(url: string): OpenPdf {
  const port = new PdfjsWorker();
  const worker = PDFWorker.create({ port });
  const task = getDocument({
    url,
    worker,
    cMapUrl: `${ASSETS}/cmaps/`,
    iccUrl: `${ASSETS}/iccs/`,
    standardFontDataUrl: `${ASSETS}/standard_fonts/`,
    wasmUrl: `${ASSETS}/wasm/`,
  });

  function stop() {
    worker.destroy();
    port.terminate();
  }

  return {
    document: task.promise,
    close: () => void task.destroy().then(stop, stop),
  };
}
