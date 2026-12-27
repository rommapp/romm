import type { EJSCoresMaps } from "@/utils";

export function ejsCoresFixture(
  overrides: Partial<EJSCoresMaps> = {},
): EJSCoresMaps {
  return {
    EJS_CORES: {
      psx: ["pcsx_rearmed", "mednafen_psx_hw"],
      snes: ["snes9x"],
      dos: ["dosbox_pure"],
    },
    ...overrides,
  };
}
