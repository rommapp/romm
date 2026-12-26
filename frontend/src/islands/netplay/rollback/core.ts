import type { PadInput } from "./protocol";
import type { RollbackCore } from "./session";

/** The Emscripten module `netcores/build.py` makes of a core. */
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
  (options?: { wasmBinary?: ArrayBuffer }) => Promise<Module>;

export interface Picture {
  pixels: Uint8ClampedArray<ArrayBuffer>;
  width: number;
  height: number;
}

/** Two signed bytes become the two signed 16-bit axes libretro reads. */
function axes(pair: number): number {
  const wide = (byte: number) => (((byte << 24) >> 24) * 256) & 0xffff;
  return (wide(pair & 0xff) | (wide((pair >>> 8) & 0xff) << 16)) >>> 0;
}

/** What a game needs from an emulator beyond the frames a session steps. */
export interface Machine extends RollbackCore {
  readonly fps: number;
  readonly sampleRate: number;
  /** Width over height of the picture as shown. */
  readonly aspect: number;
  readonly stateSize: number;
  /** A copy of the state in `slot`. */
  state(slot: number): Uint8Array<ArrayBuffer>;
  /** Puts the machine in `bytes`, a state from the same build and game, through `slot`. */
  setState(slot: number, bytes: Uint8Array): void;
  /** The battery save of each cartridge, null for one without. */
  saves(): (Uint8Array<ArrayBuffer> | null)[];
  setSaves(saves: readonly (Uint8Array | null)[]): void;
  picture(): Picture | null;
  sound(): Int16Array;
}

export interface GameImage {
  name: string;
  bytes: Uint8Array;
}

export interface BootSettings {
  wasmBinary?: ArrayBuffer;
  options?: Record<string, string>;
}

/** A fresh module with its options set, and no game yet. */
export async function openModule<Module extends NetcoreModule>(
  factory: NetcoreFactory<Module>,
  settings: BootSettings,
): Promise<Module> {
  const module = await factory(
    settings.wasmBinary ? { wasmBinary: settings.wasmBinary } : {},
  );
  for (const [key, value] of Object.entries(settings.options ?? {})) {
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

  protected constructor(module: NetcoreModule) {
    this.module = module;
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
    return new Netcore(module);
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

  state(slot: number): Uint8Array<ArrayBuffer> {
    const at = this.module._nc_slot(slot);
    return this.module.HEAPU8.slice(at, at + this.stateSize);
  }

  setState(slot: number, bytes: Uint8Array): void {
    if (bytes.length !== this.stateSize) {
      throw new Error("The state is from another build");
    }
    this.module.HEAPU8.set(bytes, this.module._nc_slot(slot));
    this.load(slot);
  }

  saves(): (Uint8Array<ArrayBuffer> | null)[] {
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
    const at = this.module._nc_video();
    if (!at) return null;
    const width = this.module._nc_video_width();
    const height = this.module._nc_video_height();
    const pixels = new Uint8ClampedArray(
      this.module.HEAPU8.buffer,
      at,
      width * height * 4,
    );
    return { pixels, width, height };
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
