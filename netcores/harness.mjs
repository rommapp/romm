// Loads a netplay core into Node, for the tests beside this file.
import { readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const DIRTY_HEAP = 96 << 20;
const dist = resolve(import.meta.dirname, "dist");

export const dirtyStack = (nc) =>
  nc.HEAPU8.fill(
    0xa5,
    nc._emscripten_stack_get_end(),
    nc._emscripten_stack_get_current(),
  );

/** A dirty core starts in used memory, so what it never initialised shows up. */
export const bootCore = async (core, game, dirty = false) => {
  const { options = {} } = JSON.parse(
    readFileSync(resolve(dist, `${core}.json`), "utf8"),
  );
  const url = pathToFileURL(resolve(dist, `${core}.mjs`));
  const nc = await (await import(url.href)).default();
  if (dirty) {
    const block = nc._malloc(DIRTY_HEAP);
    nc.HEAPU8.fill(0xa5, block, block + DIRTY_HEAP);
    nc._free(block);
    dirtyStack(nc);
  }
  for (const [key, value] of Object.entries(options)) {
    const pair = [nc.stringToNewUTF8(key), nc.stringToNewUTF8(value)];
    nc._nc_set_option(...pair);
    pair.forEach((text) => nc._free(text));
  }
  const bytes = readFileSync(game);
  const ptr = nc._malloc(bytes.length);
  nc.HEAPU8.set(bytes, ptr);
  if (
    !nc._nc_load_game(
      ptr,
      bytes.length,
      nc.stringToNewUTF8(`/${basename(game)}`),
    )
  )
    throw new Error("The core refused the game");
  return nc;
};

// Seeded, so a failure can be reproduced.
export const randomInputs = (total) => {
  let seed = 12345;
  const random = () =>
    (seed = (Math.imul(seed, 1103515245) + 12345) >>> 0) >>> 16;
  const inputs = [];
  for (let f = 0, a = 0, b = 0; f < total; f++) {
    if (f % 7 === 0) a = random() & 0xffff;
    if (f % 11 === 0) b = random() & 0xffff;
    // Start and Select reset some games, so they are pressed rarely.
    inputs.push([a & (f % 97 ? ~0xc : ~0), b & ~0xc]);
  }
  return inputs;
};
