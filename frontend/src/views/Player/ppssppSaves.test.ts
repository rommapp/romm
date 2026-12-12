import { unzipSync, zipSync } from "fflate";
import { describe, expect, it, vi } from "vitest";
import {
  adaptPpssppSaves,
  createPpssppSaves,
  type EmscriptenFS,
  ppssppSavesOf,
} from "./ppssppSaves";

const ROOT = "/data/saves/PSP/SAVEDATA";
const DIR_MODE = 0o040000;
const FILE_MODE = 0o100000;

type Node = { dir: true } | { dir: false; data: Uint8Array; mtime: number };

/** An in-memory stand-in for Emscripten's FS. */
function createFS() {
  const nodes = new Map<string, Node>([["/", { dir: true }]]);
  let clock = 1;
  const parentOf = (path: string) =>
    path.slice(0, path.lastIndexOf("/")) || "/";
  const FS: EmscriptenFS = {
    analyzePath: (path) => ({ exists: nodes.has(path) }),
    readdir: (path) => [
      ".",
      "..",
      ...[...nodes.keys()]
        .filter((key) => key !== "/" && parentOf(key) === path)
        .map((key) => key.slice(key.lastIndexOf("/") + 1)),
    ],
    stat: (path) => {
      const node = nodes.get(path)!;
      return node.dir
        ? { mode: DIR_MODE, size: 0, mtime: 0 }
        : { mode: FILE_MODE, size: node.data.byteLength, mtime: node.mtime };
    },
    isDir: (mode) => mode === DIR_MODE,
    readFile: (path) => {
      const node = nodes.get(path);
      if (!node || node.dir) throw new Error(`ENOENT ${path}`);
      return node.data;
    },
    writeFile: (path, data) => {
      if (!nodes.get(parentOf(path))?.dir) throw new Error(`ENOENT ${path}`);
      nodes.set(path, { dir: false, data, mtime: clock++ });
    },
    mkdir: (path) => {
      nodes.set(path, { dir: true });
    },
    unlink: (path) => {
      nodes.delete(path);
    },
    rmdir: (path) => {
      nodes.delete(path);
    },
  };
  const put = (path: string, bytes: number[]) => {
    let current = "";
    for (const segment of parentOf(path).split("/").filter(Boolean)) {
      current += `/${segment}`;
      if (!nodes.has(current)) FS.mkdir(current);
    }
    FS.writeFile(path, new Uint8Array(bytes));
  };
  return { FS, nodes, put };
}

const entriesOf = (archive: Uint8Array | null) =>
  archive ? Object.keys(unzipSync(archive)).sort() : [];

describe("createPpssppSaves", () => {
  it("has no save before the game writes one", () => {
    const { FS } = createFS();

    expect(createPpssppSaves(FS, ROOT, null).read()).toBeNull();
  });

  it("packs the folder the game writes while it runs", () => {
    const { FS, put } = createFS();
    const saves = createPpssppSaves(FS, ROOT, null);

    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1, 2]);
    put(`${ROOT}/ULUS10041DATA00/PARAM.SFO`, [3]);

    const archive = saves.read();
    expect(entriesOf(archive)).toEqual([
      "ULUS10041DATA00/DATA.BIN",
      "ULUS10041DATA00/PARAM.SFO",
    ]);
    expect(unzipSync(archive!)["ULUS10041DATA00/DATA.BIN"]).toEqual(
      new Uint8Array([1, 2]),
    );
  });

  // Every game played in the browser shares the stick.
  it("leaves out another game's folders the session did not touch", () => {
    const { FS, put } = createFS();
    put(`${ROOT}/NPUH10001DATA/DATA.BIN`, [9]);
    const saves = createPpssppSaves(FS, ROOT, null);

    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1]);

    expect(entriesOf(saves.read())).toEqual(["ULUS10041DATA00/DATA.BIN"]);
  });

  it("claims a folder that existed before the game rewrote it", () => {
    const { FS, put } = createFS();
    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1]);
    const saves = createPpssppSaves(FS, ROOT, null);
    expect(saves.read()).toBeNull();

    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [2]);

    expect(entriesOf(saves.read())).toEqual(["ULUS10041DATA00/DATA.BIN"]);
  });

  it("claims the folders the rom's save target names from the start", () => {
    const { FS, put } = createFS();
    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1]);
    put(`${ROOT}/ulus10041SYS/DATA.BIN`, [2]);
    put(`${ROOT}/NPUH10001DATA/DATA.BIN`, [3]);

    const saves = createPpssppSaves(FS, ROOT, "ULUS10041");

    expect(entriesOf(saves.read())).toEqual([
      "ULUS10041DATA00/DATA.BIN",
      "ulus10041SYS/DATA.BIN",
    ]);
  });

  it("keeps another title's folder the game writes out of a targeted save", () => {
    const { FS, put } = createFS();
    const saves = createPpssppSaves(FS, ROOT, "UCES00001");

    put(`${ROOT}/UCES00001PROFILE/DATA.BIN`, [1]);
    put(`${ROOT}/PPCD00001DLS001/DATA.BIN`, [2]);

    expect(entriesOf(saves.read())).toEqual(["UCES00001PROFILE/DATA.BIN"]);
  });

  // The save sync compares bytes, so an unchanged folder must not look new.
  it("packs the same files into the same bytes", () => {
    const { FS, put } = createFS();
    const saves = createPpssppSaves(FS, ROOT, null);
    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1, 2, 3]);

    expect(saves.read()).toEqual(saves.read());
  });

  it("restores an archive's folders over the stick", () => {
    const { FS, nodes, put } = createFS();
    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [9]);
    put(`${ROOT}/ULUS10041DATA00/STALE.BIN`, [9]);
    const saves = createPpssppSaves(FS, ROOT, null);

    const changed = saves.write(
      zipSync({ "ULUS10041DATA00/DATA.BIN": new Uint8Array([1]) }),
    );

    expect(changed).toBe(true);
    expect(nodes.has(`${ROOT}/ULUS10041DATA00/STALE.BIN`)).toBe(false);
    expect(FS.readFile(`${ROOT}/ULUS10041DATA00/DATA.BIN`)).toEqual(
      new Uint8Array([1]),
    );
    expect(entriesOf(saves.read())).toEqual(["ULUS10041DATA00/DATA.BIN"]);
  });

  it("reports no change when the stick already holds the archive", () => {
    const { FS, put } = createFS();
    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1]);
    const saves = createPpssppSaves(FS, ROOT, null);

    expect(
      saves.write(zipSync({ "ULUS10041DATA00/DATA.BIN": new Uint8Array([1]) })),
    ).toBe(false);
  });

  it("creates the stick on a browser that never ran the core", () => {
    const { FS } = createFS();
    const saves = createPpssppSaves(FS, ROOT, null);

    saves.write(zipSync({ "ULUS10041DATA00/DATA.BIN": new Uint8Array([1]) }));

    expect(FS.readFile(`${ROOT}/ULUS10041DATA00/DATA.BIN`)).toEqual(
      new Uint8Array([1]),
    );
  });

  it("drops folders the restored save lacks from the next upload", () => {
    const { FS, put } = createFS();
    const saves = createPpssppSaves(FS, ROOT, null);
    put(`${ROOT}/ULUS10041DATA01/DATA.BIN`, [5]);
    expect(entriesOf(saves.read())).toEqual(["ULUS10041DATA01/DATA.BIN"]);

    saves.write(zipSync({ "ULUS10041DATA00/DATA.BIN": new Uint8Array([1]) }));

    expect(entriesOf(saves.read())).toEqual(["ULUS10041DATA00/DATA.BIN"]);
  });

  it("writes nothing outside a save folder", () => {
    const { FS, nodes } = createFS();
    const saves = createPpssppSaves(FS, ROOT, null);

    saves.write(
      zipSync({
        "../ESCAPE.BIN": new Uint8Array([1]),
        "LOOSE.BIN": new Uint8Array([1]),
        "ULUS10041DATA00/DATA.BIN": new Uint8Array([1]),
      }),
    );

    expect([...nodes.keys()].filter((key) => key.endsWith(".BIN"))).toEqual([
      `${ROOT}/ULUS10041DATA00/DATA.BIN`,
    ]);
  });

  it("finds the save folders of an archive packed from the whole stick", () => {
    const { FS, nodes } = createFS();
    const saves = createPpssppSaves(FS, ROOT, null);

    saves.write(
      zipSync({ "PSP/SAVEDATA/ULUS10041DATA00/DATA.BIN": new Uint8Array([1]) }),
    );

    expect([...nodes.keys()].filter((key) => key.endsWith(".BIN"))).toEqual([
      `${ROOT}/ULUS10041DATA00/DATA.BIN`,
    ]);
    expect(entriesOf(saves.read())).toEqual(["ULUS10041DATA00/DATA.BIN"]);
  });

  it("refuses bytes that are not an archive", () => {
    const { FS } = createFS();
    const saves = createPpssppSaves(FS, ROOT, null);

    expect(() => saves.write(new Uint8Array([1, 2, 3]))).toThrow();
  });

  it("refuses an archive without a save folder, keeping the stick's", () => {
    const { FS, put } = createFS();
    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1]);
    const saves = createPpssppSaves(FS, ROOT, "ULUS10041");

    expect(() =>
      saves.write(zipSync({ "LOOSE.BIN": new Uint8Array([2]) })),
    ).toThrow();
    expect(entriesOf(saves.read())).toEqual(["ULUS10041DATA00/DATA.BIN"]);
  });
});

describe("adaptPpssppSaves", () => {
  const rom = { save_target: null, save_target_layout: null };

  function emulatorFor(core: string) {
    const { FS, put } = createFS();
    const gameManager = {
      FS,
      getSaveFile: vi.fn(() => null),
      getSaveFilePath: () => "/data/saves/Game.srm",
    };
    return { emulator: { getCore: () => core, gameManager }, put };
  }

  it("reads the save folders in place of PPSSPP's missing save file", () => {
    const { emulator, put } = emulatorFor("ppsspp");

    adaptPpssppSaves(emulator, rom);
    put(`${ROOT}/ULUS10041DATA00/DATA.BIN`, [1]);

    expect(ppssppSavesOf(emulator.gameManager)).toBeDefined();
    expect(entriesOf(emulator.gameManager.getSaveFile())).toEqual([
      "ULUS10041DATA00/DATA.BIN",
    ]);
  });

  it("leaves other cores' save file alone", () => {
    const { emulator } = emulatorFor("snes9x");
    const getSaveFile = emulator.gameManager.getSaveFile;

    adaptPpssppSaves(emulator, rom);

    expect(emulator.gameManager.getSaveFile).toBe(getSaveFile);
    expect(ppssppSavesOf(emulator.gameManager)).toBeUndefined();
  });
});
