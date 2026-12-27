import { describe, expect, it, vi } from "vitest";
import { Netcore, type NetcoreModule } from "./core";

const SIZE = 16;

/** A module with only the state and picture functions, whose memory can grow. */
function fakeModule({ shared = false, drawn = false } = {}) {
  const slots = new Map<number, Uint8Array>();
  const slotAt = (slot: number) => 1024 + (shared ? 0 : slot * SIZE);
  const module = {
    HEAPU8: new Uint8Array(4096),
    stringToNewUTF8: () => 0,
    _malloc: () => 0,
    _nc_load_game: () => 1,
    _nc_state_size: () => SIZE,
    _nc_slot(slot: number) {
      const before = module.HEAPU8;
      module.HEAPU8 = before.slice();
      // What a grown WebAssembly memory does to the views on the old one.
      structuredClone(before.buffer, { transfer: [before.buffer] });
      return slotAt(slot);
    },
    _nc_slot_written: vi.fn((slot: number) => {
      const at = slotAt(slot);
      slots.set(slot, module.HEAPU8.slice(at, at + SIZE));
      return 1;
    }),
    _nc_load: (slot: number) => (slots.has(slot) ? 1 : 0),
    _nc_video: () => (drawn ? 0 : 2048),
    _nc_video_width: () => 8,
    _nc_video_height: () => 4,
  };
  return { module, slots };
}

function boot(
  { module }: ReturnType<typeof fakeModule>,
  canvas?: HTMLCanvasElement,
) {
  return Netcore.boot(
    () => Promise.resolve(module as unknown as NetcoreModule),
    { name: "game", bytes: new Uint8Array(1) },
    canvas ? { canvas } : {},
  );
}

describe("Netcore", () => {
  it("hands a state to a core that keeps its own copy", async () => {
    const fake = fakeModule({ shared: true });
    const core = await boot(fake);
    const state = Uint8Array.from({ length: SIZE }, (_, i) => i + 1);
    core.setState(3, state);
    expect(fake.slots.get(3)).toEqual(state);
  });

  it.each([
    [true, 0],
    [false, SIZE],
  ])("counts slots that share memory: %s as %i bytes", async (shared, size) => {
    expect((await boot(fakeModule({ shared }))).slotSize).toBe(size);
  });

  it("fits the canvas of a WebGL core to its frames", async () => {
    const canvas = document.createElement("canvas");
    const core = await boot(fakeModule({ drawn: true }), canvas);
    expect(core.picture()).toBeNull();
    expect([canvas.width, canvas.height]).toEqual([8, 4]);
    expect(core.picture()).toEqual({ canvas, width: 8, height: 4 });
  });

  it("reads the pixels of any other core from its memory", async () => {
    const picture = (await boot(fakeModule())).picture();
    expect(picture).toMatchObject({ width: 8, height: 4 });
    expect(picture && "pixels" in picture && picture.pixels.length).toBe(128);
  });
});
