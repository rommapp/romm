import { strToU8, zipSync } from "fflate";
import { describe, expect, it, vi } from "vitest";
import {
  type DosArchiveEmulator,
  keepDosArchiveWhole,
} from "./playerDosArchive";

type CheckCompression = NonNullable<DosArchiveEmulator["checkCompression"]>;

function zip(...names: string[]): Uint8Array {
  return zipSync(Object.fromEntries(names.map((name) => [name, strToU8("x")])));
}

function emulator({ core = "dos", name = "Game.zip", nightly = false } = {}) {
  const checkCompression = vi.fn<CheckCompression>(() => Promise.resolve({}));
  const instance: DosArchiveEmulator & { checkCompression: CheckCompression } =
    {
      getCore: () => core,
      getBaseFileName: () => name,
      checkCompression,
      downloadGameFile: nightly ? undefined : () => undefined,
    };
  return { checkCompression, instance };
}

/** The files the core is given for `data`, or null when EmulatorJS unpacks it. */
async function filesFor(
  data: Uint8Array,
  options?: Parameters<typeof emulator>[0],
) {
  const { instance, checkCompression } = emulator(options);
  keepDosArchiveWhole(instance);
  const onFile = vi.fn();
  await instance.checkCompression(data, "Decompress Game Data", onFile);
  return checkCompression.mock.calls.length ? null : onFile.mock.calls;
}

describe("keepDosArchiveWhole", () => {
  it.each([
    ["at the root", ["README.TXT", "GAME.EXE"]],
    ["in a folder", ["GAME/README.TXT", "GAME/game.com"]],
    ["as a batch file", ["DATA.DAT", "START.BAT"]],
  ])("keeps a ZIP with a program %s whole", async (_, names) => {
    const data = zip(...names);
    expect(await filesFor(data)).toEqual([["Game.zip", data]]);
  });

  it("decodes the name, which comes from the URL", async () => {
    const data = zip("GAME.EXE");
    expect(await filesFor(data, { name: "100%25%20Game.zip" })).toEqual([
      ["100% Game.zip", data],
    ]);
  });

  it("names a folder's download so the core reads it as a ZIP", async () => {
    const data = zip("GAME.EXE");
    expect(await filesFor(data, { name: "Game" })).toEqual([
      ["Game.zip", data],
    ]);
  });

  it.each([
    ["a DOSBox setup", zip("GAME.EXE", "AUTORUN.CONF")],
    ["a disc image", zip("GAME.ISO")],
    ["a file that is not a ZIP", strToU8("MZ program")],
  ])("leaves %s to EmulatorJS", async (_, data) => {
    expect(await filesFor(data)).toBeNull();
  });

  it("leaves other cores and nightly builds alone", async () => {
    const data = zip("GAME.EXE");
    expect(await filesFor(data, { core: "snes" })).toBeNull();
    expect(await filesFor(data, { nightly: true })).toBeNull();
  });

  it("leaves the core's own download, which passes no callback, alone", async () => {
    const { instance, checkCompression } = emulator();
    keepDosArchiveWhole(instance);
    await instance.checkCompression(zip("GAME.EXE"));
    expect(checkCompression).toHaveBeenCalledOnce();
  });
});
