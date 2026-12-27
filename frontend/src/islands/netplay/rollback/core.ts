import type { PadInput } from "./protocol";
import type { RollbackCore } from "./session";

/** The Emscripten module that rommapp/netplay builds of a core. */
export interface NetcoreModule {
  HEAPU8: Uint8Array<ArrayBuffer>;
  HEAP16: Int16Array<ArrayBuffer>;
  stringToNewUTF8(text: string): number;
  _malloc(size: number): number;
  _free(pointer: number): void;
  _nc_protocol(): number;
  _nc_set_option(key: number, value: number): void;
  _nc_load_game(data: number, size: number, path: number): number;
  _nc_fps(): number;
  _nc_sample_rate(): number;
  _nc_aspect(): number;
  _nc_set_input(
    port: number,
    buttons: number,
    left: number,
    right: number,
  ): void;
  _nc_run(show: number): void;
  _nc_state_size(): number;
  _nc_slot(slot: number): number;
  /** Takes in what was written over the copy `_nc_slot` gave. */
  _nc_slot_written(slot: number): number;
  _nc_save(slot: number): number;
  _nc_load(slot: number): number;
  _nc_hash(slot: number): number;
  _nc_sram(): number;
  _nc_sram_size(): number;
  _nc_video(): number;
  _nc_video_width(): number;
  _nc_video_height(): number;
  _nc_audio(): number;
  _nc_audio_frames(): number;
}

export type NetcoreFactory<Module extends NetcoreModule = NetcoreModule> =
  (options?: {
    wasmBinary?: ArrayBuffer;
    canvas?: HTMLCanvasElement;
  }) => Promise<Module>;

/** A shown frame: its pixels, or the canvas a WebGL core drew it on. */
export type Picture = { width: number; height: number } & (
  { pixels: Uint8ClampedArray<ArrayBuffer> } | { canvas: HTMLCanvasElement }
);

/** Two signed bytes become the two signed 16-bit axes libretro reads. */
function axes(pair: number): number {
  const wide = (byte: number) => (((byte << 24) >> 24) * 256) & 0xffff;
  return (wide(pair & 0xff) | (wide((pair >>> 8) & 0xff) << 16)) >>> 0;
}

/** The battery save of each cartridge, null for one without. */
export type Saves = (Uint8Array<ArrayBuffer> | null)[];

/** What a game needs from an emulator beyond the frames a session steps. */
export interface Machine extends RollbackCore {
  readonly fps: number;
  readonly sampleRate: number;
  /** Width over height of the picture as shown. */
  readonly aspect: number;
  readonly stateSize: number;
  /** Memory each kept state takes, or 0 when states share their unchanged pages. */
  readonly slotSize: number;
  /** A copy of the state in `slot`. */
  state(slot: number): Uint8Array<ArrayBuffer>;
  /** Puts the machine in `bytes`, a state from the same build and game, through `slot`. */
  setState(slot: number, bytes: Uint8Array): void;
  saves(): Saves;
  setSaves(saves: readonly (Uint8Array | null)[]): void;
  picture(): Picture | null;
  sound(): Int16Array;
  /** Frees the WebGL context, which browsers limit. The machine cannot be used afterwards. */
  close(): void;
}

export interface GameImage {
  name: string;
  bytes: Uint8Array;
}

export interface BootSettings {
  wasmBinary?: ArrayBuffer;
  /** Where a WebGL core draws. It must be new, since its context belongs to the core for good. */
  canvas?: HTMLCanvasElement;
  options?: Record<string, string>;
}

/** A fresh module with its options set, and no game yet. */
export async function openModule<Module extends NetcoreModule>(
  factory: NetcoreFactory<Module>,
  { options = {}, ...given }: BootSettings,
): Promise<Module> {
  const module = await factory(given);
  for (const [key, value] of Object.entries(options)) {
    const pair = [key, value].map((text) => module.stringToNewUTF8(text));
    module._nc_set_option(pair[0]!, pair[1]!);
    pair.forEach((pointer) => module._free(pointer));
  }
  return module;
}

/** Copies a game into the module, which owns it from then on. */
export function copyIn(
  module: NetcoreModule,
  game: GameImage,
): [data: number, size: number, path: number] {
  const data = module._malloc(game.bytes.length);
  module.HEAPU8.set(game.bytes, data);
  return [data, game.bytes.length, module.stringToNewUTF8(`/${game.name}`)];
}

/** One emulated machine, stepped by a session instead of by a clock. */
export class Netcore implements Machine {
  protected readonly module: NetcoreModule;
  private readonly canvas: HTMLCanvasElement | undefined;

  protected constructor(module: NetcoreModule, canvas?: HTMLCanvasElement) {
    this.module = module;
    this.canvas = canvas;
  }

  /** Boots `game`; every player must pass the same bytes and options. */
  static async boot(
    factory: NetcoreFactory,
    game: GameImage,
    settings: BootSettings = {},
  ): Promise<Netcore> {
    const module = await openModule(factory, settings);
    if (!module._nc_load_game(...copyIn(module, game))) {
      throw new Error("The core refused the game");
    }
    return new Netcore(module, settings.canvas);
  }

  get fps(): number {
    return this.module._nc_fps();
  }

  get sampleRate(): number {
    return this.module._nc_sample_rate();
  }

  get aspect(): number {
    const aspect = this.module._nc_aspect();
    if (aspect > 0) return aspect;
    const picture = this.picture();
    return picture ? picture.width / picture.height : 4 / 3;
  }

  get stateSize(): number {
    return this.module._nc_state_size();
  }

  get slotSize(): number {
    // A core whose slots share memory pages exports every slot to the same flat copy.
    const shared = this.module._nc_slot(0) === this.module._nc_slot(1);
    return shared ? 0 : this.stateSize;
  }

  state(slot: number): Uint8Array<ArrayBuffer> {
    const at = this.module._nc_slot(slot);
    return this.module.HEAPU8.slice(at, at + this.stateSize);
  }

  setState(slot: number, bytes: Uint8Array): void {
    if (bytes.length !== this.stateSize) {
      throw new Error("The state is from another build");
    }
    // The call may grow the memory, which replaces HEAPU8.
    const at = this.module._nc_slot(slot);
    this.module.HEAPU8.set(bytes, at);
    if (!this.module._nc_slot_written(slot)) {
      throw new Error("The core refused the state");
    }
    this.load(slot);
  }

  saves(): Saves {
    return [this.sram()];
  }

  setSaves(saves: readonly (Uint8Array | null)[]): void {
    if (saves[0]) this.setSram(saves[0]);
  }

  setInput(player: number, { buttons, sticks }: PadInput): void {
    this.module._nc_set_input(
      player,
      buttons,
      axes(sticks & 0xffff),
      axes(sticks >>> 16),
    );
  }

  run(show: boolean): void {
    this.module._nc_run(show ? 1 : 0);
  }

  // Throws, because a session that carried on would replay from the wrong frame.
  save(slot: number): void {
    if (!this.module._nc_save(slot)) throw new Error("Saving a state failed");
  }

  load(slot: number): void {
    if (!this.module._nc_load(slot)) throw new Error("Loading a state failed");
  }

  hash(slot: number): number {
    return this.module._nc_hash(slot);
  }

  /** The battery save, or null for a game without one. */
  sram(): Uint8Array<ArrayBuffer> | null {
    const size = this.module._nc_sram_size();
    if (!size) return null;
    const at = this.module._nc_sram();
    return this.module.HEAPU8.slice(at, at + size);
  }

  /** Every player calls this with the same bytes, before the first frame. */
  setSram(bytes: Uint8Array): void {
    const size = Math.min(bytes.length, this.module._nc_sram_size());
    this.module.HEAPU8.set(bytes.subarray(0, size), this.module._nc_sram());
  }

  /** The last shown frame, in memory the next one overwrites. */
  picture(): Picture | null {
    const width = this.module._nc_video_width();
    const height = this.module._nc_video_height();
    const at = this.module._nc_video();
    if (!at) return this.drawnPicture(width, height);
    const pixels = new Uint8ClampedArray(
      this.module.HEAPU8.buffer,
      at,
      width * height * 4,
    );
    return { pixels, width, height };
  }

  private drawnPicture(width: number, height: number): Picture | null {
    const { canvas } = this;
    if (!canvas || !width || !height) return null;
    if (canvas.width !== width || canvas.height !== height) {
      // This frame was cut to the old size; the next one fits.
      Object.assign(canvas, { width, height });
      return null;
    }
    return { canvas, width, height };
  }

  close(): void {
    const drew = !this.module._nc_video() && this.module._nc_video_width() > 0;
    if (!drew) return;
    this.canvas
      ?.getContext("webgl2")
      ?.getExtension("WEBGL_lose_context")
      ?.loseContext();
  }

  /** Interleaved stereo of the last shown frame, in memory the next one overwrites. */
  sound(): Int16Array {
    const at = this.module._nc_audio() / 2;
    return this.module.HEAP16.subarray(
      at,
      at + this.module._nc_audio_frames() * 2,
    );
  }
}
