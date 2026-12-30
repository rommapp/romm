import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  createPico8Runtime,
  type Fake08Module,
  PICO8_HEIGHT,
  PICO8_WIDTH,
} from "./pico8Runtime";

const heap = new Uint8Array(new ArrayBuffer(64 * 1024));
const context = {
  createImageData: vi.fn((): ImageData => ({
    data: new Uint8ClampedArray(PICO8_WIDTH * PICO8_HEIGHT * 4),
    width: PICO8_WIDTH,
    height: PICO8_HEIGHT,
    colorSpace: "srgb",
  })),
  putImageData: vi.fn(),
};
const canvasContext: Partial<CanvasRenderingContext2D> = context;

// Hand out distinct addresses so the palette and audio buffers do not alias.
let nextAddress = 200;
const files = new Map<string, Uint8Array>();
const fakeModule = {
  HEAPU8: heap,
  FS: {
    mkdirTree: vi.fn(),
    writeFile: vi.fn((path: string, data: Uint8Array) => {
      files.set(path, data);
    }),
    readFile: vi.fn((path: string) => files.get(path)!),
    readdir: vi.fn(() => [
      ".",
      "..",
      ...[...files.keys()].map((path) => path.split("/").pop()!),
    ]),
  },
  _f08_init: vi.fn(),
  _f08_load_cart_data: vi.fn(() => 0),
  _f08_step_frame: vi.fn(),
  _f08_get_framebuffer_ptr: vi.fn(() => 100),
  _f08_get_palette_rgba: vi.fn((pointer: number) => {
    heap[pointer + 4] = 1;
    heap[pointer + 5] = 2;
    heap[pointer + 6] = 3;
    heap[pointer + 8] = 4;
    heap[pointer + 9] = 5;
    heap[pointer + 10] = 6;
  }),
  _f08_get_target_fps: vi.fn(() => 30),
  _f08_get_last_error: vi.fn(() => 0),
  _f08_set_inputs: vi.fn(),
  _f08_fill_audio_buffer: vi.fn((pointer: number) => {
    new Int16Array(heap.buffer, pointer, 2).set([1000, -1000]);
    return 2;
  }),
  _f08_get_audio_sample_rate: vi.fn(() => 22050),
  _malloc: vi.fn((size: number) => {
    const address = nextAddress;
    nextAddress += size;
    return address;
  }),
  _free: vi.fn(),
  UTF8ToString: vi.fn(() => ""),
} satisfies Fake08Module;

vi.mock("@/app/_rom/Player/scriptLoader", () => ({
  loadScript: vi.fn(() => {
    window.Fake08Module = vi.fn(() => Promise.resolve(fakeModule));
    return Promise.resolve();
  }),
}));

beforeEach(() => {
  files.clear();
  nextAddress = 200;
  heap[100] = 0x21;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
    canvasContext as CanvasRenderingContext2D,
  );
});

describe("createPico8Runtime", () => {
  it("loads cartridges, maps frames to pixels, and exposes audio", async () => {
    const runtime = await createPico8Runtime(document.createElement("canvas"));

    runtime.loadCart(new Uint8Array([1, 2, 3]));
    runtime.advance({
      keyDown: 0x10,
      keyHeld: 0x30,
      mouseX: 12,
      mouseY: 34,
      mouseButtons: 1,
    });
    runtime.render();

    expect(fakeModule._f08_load_cart_data).toHaveBeenCalledWith(
      expect.any(Number),
      3,
    );
    expect(fakeModule._f08_set_inputs).toHaveBeenCalledWith(
      0x10,
      0x30,
      12,
      34,
      1,
    );
    expect(context.putImageData).toHaveBeenCalled();
    const image = context.putImageData.mock.calls[0]![0] as ImageData;
    expect([...image.data.slice(0, 8)]).toEqual([1, 2, 3, 255, 4, 5, 6, 255]);
    const audio = new Int16Array(runtime.samplesPerFrame);
    expect(runtime.readAudio(audio)).toBe(2);
    expect([...audio.slice(0, 2)]).toEqual([1000, -1000]);
    expect(runtime.frameRate).toBe(30);
    expect(runtime.audioSampleRate).toBe(22050);

    runtime.dispose();
    runtime.advance({
      keyDown: 0,
      keyHeld: 0,
      mouseX: 0,
      mouseY: 0,
      mouseButtons: 0,
    });
    expect(fakeModule._f08_step_frame).toHaveBeenCalledTimes(1);
  });

  it("frees what it allocated when an allocation fails", async () => {
    fakeModule._malloc.mockReturnValueOnce(200).mockReturnValueOnce(0);

    await expect(
      createPico8Runtime(document.createElement("canvas")),
    ).rejects.toThrow(/out of memory/);
    expect(fakeModule._free).toHaveBeenCalledWith(200);
  });

  it("restores cart data before a cart and flushes it on the way out", async () => {
    const runtime = await createPico8Runtime(document.createElement("canvas"));

    runtime.writeCartData([{ key: "celeste", bytes: new Uint8Array([1]) }]);
    expect(fakeModule.FS.mkdirTree).toHaveBeenCalledWith("/fake08/cdata");
    expect(files.get("/fake08/cdata/celeste.p8d.txt")).toEqual(
      new Uint8Array([1]),
    );

    fakeModule._f08_load_cart_data.mockImplementationOnce(() => {
      files.set("/fake08/cdata/celeste.p8d.txt", new Uint8Array([2]));
      return 0;
    });
    expect(runtime.flushCartData()).toEqual([
      { key: "celeste", bytes: new Uint8Array([2]) },
    ]);
  });
});
