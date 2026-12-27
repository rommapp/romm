import {
  Netcore,
  copyIn,
  openModule,
  type BootSettings,
  type GameImage,
  type NetcoreFactory,
  type NetcoreModule,
} from "./core";

/** What a link core exports beside the single machine's functions. */
export interface LinkModule extends NetcoreModule {
  _nc_link_set_clock(unixSeconds: number): void;
  /** Puts a game in one machine, before `_nc_load_game`; takes over the bytes. */
  _nc_link_insert(machine: number, data: number, size: number): number;
  /** Picks the machine seen and heard here, which leaves the state alone. */
  _nc_link_view(machine: number): void;
  _nc_link_sram(machine: number): number;
  _nc_link_sram_size(machine: number): number;
}

/** Two machines on one cable in one module: seat 0 plays the first, seat 1 the second. */
export class LinkNetcore extends Netcore {
  private readonly pair: LinkModule;

  private constructor(module: LinkModule) {
    super(module);
    this.pair = module;
  }

  /**
   * Boots both cartridges, showing the machine of `seat`.
   *
   * Args:
   *   clock: Unix time the cartridges' clocks start from, the same for both players.
   */
  static async bootPair(
    factory: NetcoreFactory,
    games: readonly GameImage[],
    seat: number,
    clock: number,
    settings: BootSettings = {},
  ): Promise<LinkNetcore> {
    const [first, second] = games;
    if (!first || !second) throw new Error("A link needs two games");
    const module = await openModule(
      factory as NetcoreFactory<LinkModule>,
      settings,
    );
    module._nc_link_set_clock(clock);
    for (const [machine, { bytes }] of [first, second].entries()) {
      const data = module._malloc(bytes.length);
      module.HEAPU8.set(bytes, data);
      if (!module._nc_link_insert(machine, data, bytes.length)) {
        throw new Error("The core refused a game");
      }
    }
    if (!module._nc_load_game(...copyIn(module, first))) {
      throw new Error("The core refused a game");
    }
    module._nc_link_view(seat);
    return new LinkNetcore(module);
  }

  override saves(): (Uint8Array<ArrayBuffer> | null)[] {
    return [0, 1].map((machine) => {
      const size = this.pair._nc_link_sram_size(machine);
      if (!size) return null;
      const at = this.pair._nc_link_sram(machine);
      return this.pair.HEAPU8.slice(at, at + size);
    });
  }

  override setSaves(saves: readonly (Uint8Array | null)[]): void {
    for (const [machine, save] of saves.entries()) {
      if (!save) continue;
      const size = this.pair._nc_link_sram_size(machine);
      this.pair.HEAPU8.set(
        save.subarray(0, size),
        this.pair._nc_link_sram(machine),
      );
    }
  }
}
