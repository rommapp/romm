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

export type NetcoreFactory = (options?: {
  wasmBinary?: ArrayBuffer;
}) => Promise<NetcoreModule>;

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

/** One emulated machine, stepped by a session instead of by a clock. */
export class Netcore implements RollbackCore {
  private readonly module: NetcoreModule;

  private constructor(module: NetcoreModule) {
    this.module = module;
  }

  /** Boots `game`; every player must pass the same bytes and options. */
  static async boot(
    factory: NetcoreFactory,
    game: { name: string; bytes: Uint8Array },
    settings: {
      wasmBinary?: ArrayBuffer;
      options?: Record<string, string>;
    } = {},
  ): Promise<Netcore> {
    const module = await factory(
      settings.wasmBinary ? { wasmBinary: settings.wasmBinary } : {},
    );
    for (const [key, value] of Object.entries(settings.options ?? {})) {
      const pair = [key, value].map((text) => module.stringToNewUTF8(text));
      module._nc_set_option(pair[0]!, pair[1]!);
      pair.forEach((pointer) => module._free(pointer));
    }
    const data = module._malloc(game.bytes.length);
    module.HEAPU8.set(game.bytes, data);
    const path = module.stringToNewUTF8(`/${game.name}`);
    if (!module._nc_load_game(data, game.bytes.length, path)) {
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
