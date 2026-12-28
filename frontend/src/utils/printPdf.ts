// Prints a PDF from RomM's page: each page is drawn as an image, and a print sheet
// shows those images in place of the app.
import type { PDFDocumentProxy } from "@/utils/pdfjs";

const PRINT_DPI = 150;
const PDF_POINTS_PER_INCH = 72;

let removeSheet: (() => void) | null = null;

async function drawPage(
  pdf: PDFDocumentProxy,
  pageNumber: number,
  canvas: HTMLCanvasElement,
): Promise<HTMLImageElement> {
  const page = await pdf.getPage(pageNumber);
  const viewport = page.getViewport({ scale: PRINT_DPI / PDF_POINTS_PER_INCH });
  canvas.width = Math.floor(viewport.width);
  canvas.height = Math.floor(viewport.height);
  await page.render({ canvas, viewport, intent: "print" }).promise;
  const blob = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob(resolve),
  );
  if (!blob) throw new Error(`Page ${pageNumber} could not be drawn`);
  const image = new Image();
  // Loaded but not decoded, since a manual's pages decoded together fill the memory.
  await new Promise((resolve, reject) => {
    image.onload = resolve;
    image.onerror = reject;
    image.src = URL.createObjectURL(blob);
  });
  return image;
}

/** Paper the size of the first page, as browsers take one size per print. */
async function printStyle(pdf: PDFDocumentProxy): Promise<HTMLStyleElement> {
  const { width, height } = (await pdf.getPage(1)).getViewport({ scale: 1 });
  const style = document.createElement("style");
  style.textContent = `
    .r-pdf-print { display: none }
    @page { size: ${width}pt ${height}pt; margin: 0 }
    @media print {
      html, body { height: auto !important; margin: 0 !important; overflow: visible !important; background: none !important }
      body > :not(.r-pdf-print) { display: none !important }
      .r-pdf-print { display: block }
      .r-pdf-print img { display: block; width: 100%; height: 100vh; object-fit: contain; break-after: page; break-inside: avoid }
      .r-pdf-print img:last-child { break-after: auto }
    }`;
  return style;
}

/**
 * Open the browser's print dialog for the whole document.
 *
 * @param onPage Called with the number of pages drawn so far.
 * @param signal Stops the drawing, and then nothing prints.
 */
export async function printPdf(
  pdf: PDFDocumentProxy,
  onPage: (drawn: number) => void,
  signal: AbortSignal,
): Promise<void> {
  removeSheet?.();
  const sheet = document.createElement("div");
  sheet.className = "r-pdf-print";
  const canvas = document.createElement("canvas");
  let printing = false;

  function dropImages() {
    for (const image of sheet.querySelectorAll("img")) {
      URL.revokeObjectURL(image.src);
    }
  }

  try {
    const style = await printStyle(pdf);
    for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber++) {
      if (signal.aborted) return;
      sheet.append(await drawPage(pdf, pageNumber, canvas));
      onPage(pageNumber);
    }
    if (signal.aborted) return;

    document.head.append(style);
    document.body.append(sheet);
    removeSheet = () => {
      removeSheet = null;
      style.remove();
      sheet.remove();
      dropImages();
    };
    printing = true;
    // Some browsers return from print() before the dialog closes.
    window.addEventListener("afterprint", () => removeSheet?.(), {
      once: true,
    });
    window.print();
  } finally {
    canvas.width = canvas.height = 0;
    if (!printing) dropImages();
  }
}
