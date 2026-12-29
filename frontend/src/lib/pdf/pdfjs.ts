// Sets up PDF.js: the legacy build (for browsers a few years old), one worker
// per document, and the runtime files it loads as a document needs them.
import {
  AnnotationMode,
  getDocument,
  PasswordResponses,
  PDFWorker,
  type PDFDocumentProxy,
} from "pdfjs-dist/legacy/build/pdf.mjs";
import PdfjsWorker from "pdfjs-dist/legacy/build/pdf.worker.mjs?worker";

// This module reads the library above from a global as it loads, so it comes second.
export {
  EventBus,
  FindState,
  LinkTarget,
  PDFFindController,
  PDFLinkService,
  PDFViewer,
} from "pdfjs-dist/legacy/web/pdf_viewer.mjs";

/** Where PDF.js loads the icons for a document's notes. */
export const imagesUrl = (assetsUrl: string) => `${assetsUrl}/images/`;

export { AnnotationMode };
export type { PDFDocumentProxy };
export type { PDFPageView } from "pdfjs-dist/legacy/web/pdf_viewer.mjs";

export interface OpenPdf {
  document: Promise<PDFDocumentProxy>;
  /** Stop loading or drop the document, and end its worker. */
  close: () => void;
}

/** Called when a PDF needs a password, then again with `wrong` set until one works. */
export type AskPdfPassword = (
  unlock: (password: string) => void,
  wrong: boolean,
) => void;

/** `assetsUrl` is the folder that serves PDF.js's cmaps, iccs, fonts and wasm. */
export function openPdf(
  url: string,
  assetsUrl: string,
  askPassword: AskPdfPassword,
): OpenPdf {
  const port = new PdfjsWorker();
  const worker = PDFWorker.create({ port });
  const task = getDocument({
    url,
    worker,
    cMapUrl: `${assetsUrl}/cmaps/`,
    iccUrl: `${assetsUrl}/iccs/`,
    standardFontDataUrl: `${assetsUrl}/standard_fonts/`,
    wasmUrl: `${assetsUrl}/wasm/`,
  });

  task.onPassword = (unlock: (password: string) => void, reason: number) =>
    askPassword(unlock, reason === PasswordResponses.INCORRECT_PASSWORD);

  // If a worker passed to PDF.js never starts, PDF.js waits for it forever.
  const workerFailure = new Promise<never>((_, reject) => {
    port.addEventListener("error", ({ message }) =>
      reject(new Error(message || "The PDF.js worker did not start")),
    );
  });

  function stop() {
    worker.destroy();
    port.terminate();
  }

  return {
    document: Promise.race([task.promise, workerFailure]),
    close: () => void task.destroy().then(stop, stop),
  };
}
