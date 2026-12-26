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
  /** Puts the second machine's cartridge in; called before `_nc_load_game`. */
  _nc_load_second_game(data: number, size: number, path: number): number;
  /** Picks the machine whose picture and sound come out. */
  _nc_view(machine: number): void;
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

  /** Boots both cartridges, showing the machine of `seat`. */
  static async bootPair(
    factory: NetcoreFactory,
    games: readonly GameImage[],
    seat: number,
    settings: BootSettings = {},
  ): Promise<LinkNetcore> {
    const [first, second] = games;
    if (!first || !second) throw new Error("A link needs two games");
    const module = await openModule(
      factory as NetcoreFactory<LinkModule>,
      settings,
    );
    if (
      !module._nc_load_second_game(...copyIn(module, second)) ||
      !module._nc_load_game(...copyIn(module, first))
    ) {
      throw new Error("The core refused a game");
    }
    module._nc_view(seat);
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
