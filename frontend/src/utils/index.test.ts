import { describe, expect, it } from "vitest";
import type { Config } from "@/stores/config";
import type { Heartbeat } from "@/stores/heartbeat";
import { ejsCoresFixture } from "./ejsCores.fixtures";
import {
  formatBytes,
  getSupportedEJSCores,
  hasJsDosBundle,
  hasParchmentStory,
  isArcadeSystem,
  isEasyRpgEmulationSupported,
  isEasyRpgGame,
  isHtml5Game,
  isHtml5Supported,
  isJsDosEmulationSupported,
  isParchmentEmulationSupported,
  isPico8EmulationSupported,
  isPico8Rom,
  jsDosBundleFileIds,
  languageToEmoji,
  toBrowserLocale,
} from "./index";
import { detailedRomFixture, romFileFixture, romFixture } from "./rom.fixtures";

function makeHeartbeat(
  emulation: Partial<Heartbeat["EMULATION"]> = {},
): Heartbeat {
  return {
    EMULATION: {
      DISABLE_EMULATOR_JS: false,
      DISABLE_RUFFLE_RS: false,
      DISABLE_JSDOS: false,
      DISABLE_PICO8: false,
      DISABLE_EASYRPG: false,
      DISABLE_PARCHMENT: false,
      DISABLE_HTML5: false,
      ...ejsCoresFixture(),
      ...emulation,
    },
  } as Heartbeat;
}

function makeConfig(versions: Record<string, string> = {}): Config {
  return { PLATFORMS_VERSIONS: versions } as Config;
}

describe("isJsDosEmulationSupported", () => {
  it("supports win3x and win9x", () => {
    expect(isJsDosEmulationSupported("win3x", makeHeartbeat())).toBe(true);
    expect(isJsDosEmulationSupported("win9x", makeHeartbeat())).toBe(true);
  });

  it("is case-insensitive on the slug", () => {
    expect(isJsDosEmulationSupported("WIN3X", makeHeartbeat())).toBe(true);
  });

  it("does not claim dos or other platforms", () => {
    expect(isJsDosEmulationSupported("dos", makeHeartbeat())).toBe(false);
    expect(isJsDosEmulationSupported("flash", makeHeartbeat())).toBe(false);
    expect(isJsDosEmulationSupported("snes", makeHeartbeat())).toBe(false);
  });

  it("respects the DISABLE_JSDOS admin toggle", () => {
    expect(
      isJsDosEmulationSupported(
        "win3x",
        makeHeartbeat({ DISABLE_JSDOS: true }),
      ),
    ).toBe(false);
  });

  it("honours a PLATFORMS_VERSIONS remap onto win3x", () => {
    expect(
      isJsDosEmulationSupported(
        "dos",
        makeHeartbeat(),
        makeConfig({ dos: "win3x" }),
      ),
    ).toBe(true);
  });
});

describe("hasJsDosBundle", () => {
  it("follows the backend's bundle flag", () => {
    expect(hasJsDosBundle(romFixture({ has_jsdos_bundle: true }))).toBe(true);
    expect(hasJsDosBundle(romFixture({ has_jsdos_bundle: false }))).toBe(false);
  });

  it("rejects a missing rom", () => {
    expect(hasJsDosBundle(null)).toBe(false);
    expect(hasJsDosBundle(undefined)).toBe(false);
  });
});

describe("jsDosBundleFileIds", () => {
  const file = (id: number, file_name: string, is_top_level = true) =>
    romFileFixture({ id, file_name, is_top_level });

  it("picks the top-level bundle beside other files", () => {
    const rom = detailedRomFixture({
      files: [
        file(1, "manual.pdf"),
        file(2, "Game (1996).JSDOS"),
        file(3, "extra.jsdos", false),
      ],
    });
    expect(jsDosBundleFileIds(rom)).toEqual([2]);
  });

  it("returns none without a top-level bundle", () => {
    const rom = detailedRomFixture({ files: [file(3, "extra.jsdos", false)] });
    expect(jsDosBundleFileIds(rom)).toEqual([]);
  });

  it("skips a bundle missing from disk", () => {
    const rom = detailedRomFixture({
      files: [
        romFileFixture({
          id: 1,
          file_name: "A.jsdos",
          is_top_level: true,
          missing_from_fs: true,
        }),
        file(2, "B.jsdos"),
      ],
    });
    expect(jsDosBundleFileIds(rom)).toEqual([2]);
  });
});

describe("PICO-8 support", () => {
  it("supports the pico platform and configured remaps", () => {
    expect(isPico8EmulationSupported("pico", makeHeartbeat())).toBe(true);
    expect(
      isPico8EmulationSupported(
        "custom-pico",
        makeHeartbeat(),
        makeConfig({ "custom-pico": "pico" }),
      ),
    ).toBe(true);
    expect(isPico8EmulationSupported("snes", makeHeartbeat())).toBe(false);
  });

  it("respects the DISABLE_PICO8 admin toggle", () => {
    expect(
      isPico8EmulationSupported("pico", makeHeartbeat({ DISABLE_PICO8: true })),
    ).toBe(false);
  });

  // A `.p8.png` cart lands with fs_extension "png", so the name is the only
  // thing that identifies one.
  it("accepts .p8 and .p8.png cartridges only", () => {
    expect(
      isPico8Rom(romFixture({ fs_name: "celeste.p8", fs_extension: "p8" })),
    ).toBe(true);
    expect(
      isPico8Rom(
        romFixture({ fs_name: "slipways.p8.png", fs_extension: "png" }),
      ),
    ).toBe(true);
    expect(
      isPico8Rom(
        romFixture({ fs_name: "SLIPWAYS.P8.PNG", fs_extension: "PNG" }),
      ),
    ).toBe(true);
    expect(
      isPico8Rom(romFixture({ fs_name: "label.png", fs_extension: "png" })),
    ).toBe(false);
    expect(
      isPico8Rom(romFixture({ fs_name: "game.zip", fs_extension: "zip" })),
    ).toBe(false);
    expect(isPico8Rom(null)).toBe(false);
  });
});

describe("Parchment support", () => {
  it.each(["z-machine", "glulx", "hugo", "tads"])("supports %s", (slug) => {
    expect(isParchmentEmulationSupported(slug, makeHeartbeat())).toBe(true);
  });

  it("follows configured remaps and refuses other platforms", () => {
    expect(
      isParchmentEmulationSupported(
        "infocom",
        makeHeartbeat(),
        makeConfig({ infocom: "z-machine" }),
      ),
    ).toBe(true);
    expect(isParchmentEmulationSupported("snes", makeHeartbeat())).toBe(false);
  });

  it("respects the DISABLE_PARCHMENT admin toggle", () => {
    expect(
      isParchmentEmulationSupported(
        "z-machine",
        makeHeartbeat({ DISABLE_PARCHMENT: true }),
      ),
    ).toBe(false);
  });

  it("needs a story file, or a zip that may hold one", () => {
    expect(hasParchmentStory(romFixture({ has_if_story: true }))).toBe(true);
    expect(hasParchmentStory(romFixture({ fs_extension: "ZIP" }))).toBe(true);
    expect(hasParchmentStory(romFixture({ fs_extension: "gblorb.zip" }))).toBe(
      true,
    );
    expect(hasParchmentStory(romFixture({ fs_extension: "pdf" }))).toBe(false);
    expect(hasParchmentStory(null)).toBe(false);
  });
});

describe("HTML5 support", () => {
  it("covers the platforms browser games live on", () => {
    expect(isHtml5Supported("browser", makeHeartbeat())).toBe(true);
    expect(
      isHtml5Supported("web", makeHeartbeat(), makeConfig({ web: "browser" })),
    ).toBe(true);
    expect(isHtml5Supported("snes", makeHeartbeat())).toBe(false);
  });

  it("respects the DISABLE_HTML5 admin toggle", () => {
    expect(
      isHtml5Supported("browser", makeHeartbeat({ DISABLE_HTML5: true })),
    ).toBe(false);
  });

  it("goes by the flag the server sets", () => {
    expect(isHtml5Game(romFixture({ is_html5_game: true }))).toBe(true);
    expect(isHtml5Game(romFixture({ is_html5_game: false }))).toBe(false);
    expect(isHtml5Game(null)).toBe(false);
  });
});

describe("EasyRPG support", () => {
  it("supports the rpg-maker platform and configured remaps", () => {
    expect(isEasyRpgEmulationSupported("rpg-maker", makeHeartbeat())).toBe(
      true,
    );
    expect(
      isEasyRpgEmulationSupported(
        "easyrpg",
        makeHeartbeat(),
        makeConfig({ easyrpg: "rpg-maker" }),
      ),
    ).toBe(true);
    expect(isEasyRpgEmulationSupported("snes", makeHeartbeat())).toBe(false);
  });

  it("respects the DISABLE_EASYRPG admin toggle", () => {
    expect(
      isEasyRpgEmulationSupported(
        "rpg-maker",
        makeHeartbeat({ DISABLE_EASYRPG: true }),
      ),
    ).toBe(false);
  });

  it("follows the backend's game folder check", () => {
    expect(isEasyRpgGame(romFixture({ is_easyrpg_game: true }))).toBe(true);
    expect(isEasyRpgGame(romFixture({ is_easyrpg_game: false }))).toBe(false);
    expect(isEasyRpgGame(null)).toBe(false);
  });
});

describe("getSupportedEJSCores", () => {
  const maps = ejsCoresFixture();

  it("reads the platform's cores from the served map, in any case", () => {
    expect(getSupportedEJSCores("PSX", maps)).toEqual([
      "pcsx_rearmed",
      "mednafen_psx_hw",
    ]);
  });

  it("layers the nightly cores on when netplay is on", () => {
    expect(getSupportedEJSCores("snes", maps)).toEqual(["snes9x"]);
    expect(getSupportedEJSCores("snes", maps, true)).toEqual([
      "snes9x",
      "bsnes",
    ]);
    expect(getSupportedEJSCores("3ds", maps)).toEqual([]);
    expect(getSupportedEJSCores("3ds", maps, true)).toEqual(["azahar"]);
  });

  it("offers no core for a platform the map leaves out", () => {
    expect(getSupportedEJSCores("naomi", maps)).toEqual([]);
  });
});

describe("arcade platforms", () => {
  it("treats every arcade board as arcade hardware", () => {
    expect(isArcadeSystem("naomi")).toBe(true);
    expect(isArcadeSystem("model2")).toBe(true);
    expect(isArcadeSystem("snes")).toBe(false);
  });
});

describe("languageToEmoji", () => {
  it("tells Brazilian from European Portuguese", () => {
    expect(languageToEmoji("Brazilian Portuguese")).toBe("🇧🇷");
    expect(languageToEmoji("pt-BR")).toBe("🇧🇷");
    expect(languageToEmoji("Portuguese")).toBe("🇵🇹");
  });
});

describe("formatBytes", () => {
  it("formats a size in its own unit", () => {
    expect(formatBytes(0)).toBe("0 Bytes");
    expect(formatBytes(1023)).toBe("1023 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(1024 ** 3)).toBe("1 GB");
  });

  it("carries a size that rounds up to 1024 into the next unit", () => {
    expect(formatBytes(1024 ** 2 - 1)).toBe("1 MB");
    expect(formatBytes(1024 ** 3 - 1)).toBe("1 GB");
    expect(formatBytes(1024 ** 2 - 32)).toBe("1023.97 KB");
    expect(formatBytes(1024 ** 2 - 32, 1)).toBe("1 MB");
  });
});

describe("toBrowserLocale", () => {
  it("swaps the separator", () => {
    expect(toBrowserLocale("fr_FR")).toBe("fr-FR");
    expect(toBrowserLocale("en-US")).toBe("en-US");
  });

  it("keeps Persian dates on the Gregorian calendar", () => {
    const tag = toBrowserLocale("fa_IR");
    expect(tag).toBe("fa-IR-u-ca-gregory");
    expect(new Intl.DateTimeFormat(tag).resolvedOptions().calendar).toBe(
      "gregory",
    );
  });
});
