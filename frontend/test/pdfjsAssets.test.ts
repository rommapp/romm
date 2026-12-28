import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { listPdfjsAssets } from "../scripts/pdfjsAssets";

const PACKAGE_DIR = resolve("node_modules/pdfjs-dist");

describe("listPdfjsAssets", () => {
  it("ships what PDF.js fetches, without its script engine", () => {
    const served = [...listPdfjsAssets(PACKAGE_DIR).keys()];

    expect(served).toContain("wasm/openjpeg.wasm");
    expect(served).toContain("standard_fonts/LiberationSans-Regular.ttf");
    expect(served).toContain("images/annotation-note.svg");
    expect(served.some((file) => file.startsWith("cmaps/"))).toBe(true);
    expect(served.filter((file) => /quickjs|editor/i.test(file))).toEqual([]);
  });
});
