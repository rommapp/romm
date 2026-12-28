// Ships the files PDF.js fetches at runtime (character maps, stand-in fonts,
// image decoders, color profiles) under /assets/pdfjs, in the build and in dev.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import sirv from "sirv";
import type { Plugin } from "vite";

// Maps each served folder to its location in the package.
const FOLDERS = {
  cmaps: "cmaps",
  iccs: "iccs",
  images: "legacy/web/images",
  standard_fonts: "standard_fonts",
  wasm: "wasm",
};
const EDITOR_ICON = /^images\/(?!annotation-)/;
// The QuickJS engine runs a document's own scripts, which the viewer never does.
const UNUSED = /quickjs/i;

/** The shipped files, each with its path in the package at `packageDir`. */
export function listPdfjsAssets(packageDir: string): Map<string, string> {
  return new Map(
    Object.entries(FOLDERS).flatMap(([folder, source]) =>
      readdirSync(join(packageDir, source))
        .map((file): [string, string] => [
          `${folder}/${file}`,
          `${source}/${file}`,
        ])
        .filter(
          ([served]) => !UNUSED.test(served) && !EDITOR_ICON.test(served),
        ),
    ),
  );
}

export function pdfjsAssets(): Plugin {
  const packageDir = fileURLToPath(
    new URL("../node_modules/pdfjs-dist", import.meta.url),
  );
  return {
    name: "romm:pdfjs-assets",
    generateBundle() {
      for (const [served, source] of listPdfjsAssets(packageDir)) {
        this.emitFile({
          type: "asset",
          fileName: `assets/pdfjs/${served}`,
          source: readFileSync(join(packageDir, source)),
        });
      }
    },
    configureServer(server) {
      const assets = listPdfjsAssets(packageDir);
      const serve = sirv(packageDir, { dev: true });
      server.middlewares.use("/assets/pdfjs", (req, res, next) => {
        const [path = ""] = (req.url ?? "").split("?");
        const source = assets.get(path.slice(1));
        if (!source) return next();
        req.url = `/${source}`;
        serve(req, res, next);
      });
    },
  };
}
