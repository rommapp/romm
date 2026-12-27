import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  openBundle,
  readJsDosSettings,
  writeJsDosSetting,
  type BundleDownload,
} from "./jsDosStorage";

const BUNDLE_URL = "/api/roms/1/content/game.jsdos?file_ids=2";
// js-dos's own name for it.
const STORED_AS = "_api_roms_1_content_game.jsdos_file_ids_2";

let files: Map<string, Blob>;
const fetchMock = vi.fn();

// One flat directory stands in for the whole tree.
function directory() {
  return {
    getDirectoryHandle: () => Promise.resolve(directory()),
    getFileHandle: (name: string, options?: { create: boolean }) => {
      if (!files.has(name) && !options?.create) {
        return Promise.reject(new Error("Missing"));
      }
      return Promise.resolve({
        getFile: () => Promise.resolve(files.get(name)),
        createWritable: () => {
          const parts: Uint8Array<ArrayBuffer>[] = [];
          files.set(name, new Blob());
          return Promise.resolve({
            write: (part: Uint8Array<ArrayBuffer>) => {
              parts.push(part);
              return Promise.resolve();
            },
            close: () => {
              files.set(name, new Blob(parts));
              return Promise.resolve();
            },
            abort: () => Promise.resolve(),
          });
        },
      });
    },
  };
}

async function textOf({ read }: BundleDownload): Promise<string> {
  let text = "";
  for (let chunk = await read(); chunk; chunk = await read()) {
    text += new TextDecoder().decode(chunk);
  }
  return text;
}

beforeEach(() => {
  files = new Map();
  localStorage.clear();
  vi.stubGlobal("navigator", {
    storage: { getDirectory: () => Promise.resolve(directory()) },
  });
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockImplementation(() =>
    Promise.resolve(
      new Response("bundle", { headers: { "Content-Length": "6" } }),
    ),
  );
});

describe("openBundle", () => {
  it("downloads a bundle once and keeps it under js-dos's own name", async () => {
    const first = await openBundle(BUNDLE_URL);
    expect(first).toMatchObject({ status: 200, size: 6 });
    await expect(textOf(first)).resolves.toBe("bundle");
    expect(files.has(STORED_AS)).toBe(true);

    await expect(textOf(await openBundle(BUNDLE_URL))).resolves.toBe("bundle");
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("downloads again when an interrupted download left an empty file", async () => {
    files.set(STORED_AS, new Blob());

    await expect(textOf(await openBundle(BUNDLE_URL))).resolves.toBe("bundle");
  });

  it("still opens the bundle when the browser cannot store it", async () => {
    vi.stubGlobal("navigator", {
      storage: { getDirectory: () => Promise.reject(new Error("Denied")) },
    });

    await expect(textOf(await openBundle(BUNDLE_URL))).resolves.toBe("bundle");
  });

  it("passes on the server's refusal and stores nothing", async () => {
    fetchMock.mockResolvedValue(new Response("no", { status: 404 }));

    expect((await openBundle(BUNDLE_URL)).status).toBe(404);
    expect(files.size).toBe(0);
  });
});

describe("js-dos settings", () => {
  it("keeps what a player can change in js-dos, and nothing else", () => {
    writeJsDosSetting("jsdos.8.volume", "0.5");
    writeJsDosSetting("theme", "light");

    expect(readJsDosSettings()).toEqual({ "jsdos.8.volume": "0.5" });
    expect(localStorage.getItem("theme")).toBeNull();
  });
});
