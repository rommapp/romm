import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import { useAppLaunch } from "@/composables/useAppLaunch";
import type { SimpleRom } from "@/stores/roms";
import type { RommNativeBridge } from "@/types/rommNative";
import { romFixture } from "@/utils/rom.fixtures";
import { useCanPlay } from "./index";

// Each engine's support check is stubbed so a test can enable one route at a
// time and assert the gating around it, not the platform tables themselves.
const support = vi.hoisted(() => ({
  ejs: vi.fn(() => false),
  jsDos: vi.fn(() => false),
  pico8: vi.fn(() => false),
  pico8Rom: vi.fn(() => false),
  easyRpg: vi.fn(() => false),
  easyRpgGame: vi.fn(() => false),
  parchment: vi.fn(() => false),
  parchmentStory: vi.fn(() => false),
  ruffle: vi.fn(() => false),
  // js-dos also demands its own bundle format; on by default so the engine
  // stubs stay the only variable.
  jsDosBundle: vi.fn(() => true),
}));

const heartbeat = ref({});
// The streaming route is a store lookup rather than an engine check: a
// container configured for the platform makes the rom streamable.
const streamContainer = ref<object | null>(null);
// Same for native: the desktop shell has already answered per platform, so the
// composable only reads the cached answer.
const nativeSupported = ref(false);

vi.mock("pinia", () => ({
  storeToRefs: () => ({ value: heartbeat }),
}));
vi.mock("@/stores/config", () => ({ default: () => ({ config: {} }) }));
vi.mock("@/stores/heartbeat", () => ({ default: () => ({}) }));
vi.mock("@/islands/streaming/store", () => ({
  useStreamingStore: () => ({
    containerForPlatform: () => streamContainer.value,
  }),
}));
const canStartStream = ref(true);
const canPlayInBrowser = ref(true);
vi.mock("@/composables/useCan", () => ({
  useCan: (action: string) =>
    action === "rom.play" ? canPlayInBrowser : canStartStream,
}));
vi.mock("@/stores/native", () => ({
  useNativeStore: () => ({
    isSupportedPlatform: () => nativeSupported.value,
  }),
}));
vi.mock("@/utils", () => ({
  isEJSEmulationSupported: support.ejs,
  isJsDosEmulationSupported: support.jsDos,
  isPico8EmulationSupported: support.pico8,
  isPico8Rom: support.pico8Rom,
  isEasyRpgEmulationSupported: support.easyRpg,
  isEasyRpgGame: support.easyRpgGame,
  isParchmentEmulationSupported: support.parchment,
  hasParchmentStory: support.parchmentStory,
  isRuffleEmulationSupported: support.ruffle,
  hasJsDosBundle: support.jsDosBundle,
}));

function playableRom(overrides: Partial<SimpleRom> = {}): SimpleRom {
  return romFixture({
    name: "Chrono Trigger",
    platform_slug: "snes",
    has_file_on_disk: true,
    ...overrides,
  });
}

beforeEach(() => {
  support.ejs.mockReturnValue(false);
  support.jsDos.mockReturnValue(false);
  support.pico8.mockReturnValue(false);
  support.pico8Rom.mockReturnValue(false);
  support.easyRpg.mockReturnValue(false);
  support.easyRpgGame.mockReturnValue(false);
  support.parchment.mockReturnValue(false);
  support.parchmentStory.mockReturnValue(false);
  support.ruffle.mockReturnValue(false);
  support.jsDosBundle.mockReturnValue(true);
  streamContainer.value = null;
  canStartStream.value = true;
  canPlayInBrowser.value = true;
  nativeSupported.value = false;
  useAppLaunch().enabled.value = false;
});

describe("useCanPlay", () => {
  it.each([
    ["EJS", "ejs", "canPlayEJS", []],
    ["js-dos", "jsDos", "canPlayJsDos", []],
    ["PICO-8", "pico8", "canPlayPico8", ["pico8Rom"]],
    ["EasyRPG", "easyRpg", "canPlayEasyRpg", ["easyRpgGame"]],
    ["Parchment", "parchment", "canPlayParchment", ["parchmentStory"]],
    ["Ruffle", "ruffle", "canPlayRuffle", []],
  ] as const)(
    "reports %s support on its own flag",
    (_label, stub, flag, alsoRequires) => {
      support[stub].mockReturnValue(true);
      for (const extra of alsoRequires) support[extra].mockReturnValue(true);
      const result = useCanPlay(() => playableRom());

      expect(result[flag].value).toBe(true);
      expect(result.canPlay.value).toBe(true);
    },
  );

  // A physical game, or one whose file vanished from the library, has nothing
  // to hand the emulator: every route boots from the download endpoint.
  it.each(["ejs", "jsDos", "pico8", "easyRpg", "parchment", "ruffle"] as const)(
    "refuses %s for a rom with no file on disk",
    (stub) => {
      support[stub].mockReturnValue(true);
      const { canPlay } = useCanPlay(() =>
        playableRom({ has_file_on_disk: false }),
      );

      expect(canPlay.value).toBe(false);
      expect(support[stub]).not.toHaveBeenCalled();
    },
  );

  it("refuses every route when there is no rom", () => {
    support.ejs.mockReturnValue(true);
    support.jsDos.mockReturnValue(true);
    support.pico8.mockReturnValue(true);
    support.pico8Rom.mockReturnValue(true);
    support.easyRpg.mockReturnValue(true);
    support.easyRpgGame.mockReturnValue(true);
    support.ruffle.mockReturnValue(true);
    streamContainer.value = {};
    nativeSupported.value = true;
    const {
      canPlay,
      canPlayEJS,
      canPlayJsDos,
      canPlayPico8,
      canPlayEasyRpg,
      canPlayRuffle,
      canPlayStream,
      canPlayNative,
    } = useCanPlay(() => null);

    expect(canPlay.value).toBe(false);
    expect(canPlayEJS.value).toBe(false);
    expect(canPlayJsDos.value).toBe(false);
    expect(canPlayPico8.value).toBe(false);
    expect(canPlayEasyRpg.value).toBe(false);
    expect(canPlayRuffle.value).toBe(false);
    expect(canPlayStream.value).toBe(false);
    expect(canPlayNative.value).toBe(false);
  });

  // Streaming runs the platform's real emulator in a container, so it makes a
  // rom playable on its own even where no in-browser engine can touch it.
  it("reports streaming support on its own flag", () => {
    streamContainer.value = {};
    const { canPlay, canPlayStream } = useCanPlay(() => playableRom());

    expect(canPlayStream.value).toBe(true);
    expect(canPlay.value).toBe(true);
  });

  // The broker is handed the ROM file, so streaming needs one just as the
  // in-browser engines do.
  it("refuses streaming for a rom with no file on disk", () => {
    streamContainer.value = {};
    const { canPlay, canPlayStream } = useCanPlay(() =>
      playableRom({ has_file_on_disk: false }),
    );

    expect(canPlayStream.value).toBe(false);
    expect(canPlay.value).toBe(false);
  });

  it.each([
    ["EJS", "ejs", "canPlayEJS", []],
    ["js-dos", "jsDos", "canPlayJsDos", []],
    ["PICO-8", "pico8", "canPlayPico8", ["pico8Rom"]],
    ["EasyRPG", "easyRpg", "canPlayEasyRpg", ["easyRpgGame"]],
    ["Parchment", "parchment", "canPlayParchment", ["parchmentStory"]],
    ["Ruffle", "ruffle", "canPlayRuffle", []],
  ] as const)(
    "withholds %s without the in-browser play grant",
    (_label, stub, flag, alsoRequires) => {
      support[stub].mockReturnValue(true);
      for (const extra of alsoRequires) support[extra].mockReturnValue(true);
      canPlayInBrowser.value = false;
      const result = useCanPlay(() => playableRom());

      expect(result[flag].value).toBe(false);
      expect(result.canPlay.value).toBe(false);
    },
  );

  it("still streams without the in-browser play grant", () => {
    streamContainer.value = {};
    canPlayInBrowser.value = false;
    const { canPlay, canPlayStream } = useCanPlay(() => playableRom());

    expect(canPlayStream.value).toBe(true);
    expect(canPlay.value).toBe(true);
  });

  it("reaches a stream it may not start", () => {
    streamContainer.value = {};
    canStartStream.value = false;
    const { canReachStream, canPlayStream } = useCanPlay(() => playableRom());

    expect(canReachStream.value).toBe(true);
    expect(canPlayStream.value).toBe(false);
  });

  // The desktop shell runs a locally installed emulator, so it makes a rom
  // playable on its own even where nothing on the server can touch it.
  it("reports native support on its own flag", () => {
    nativeSupported.value = true;
    const { canPlay, canPlayNative } = useCanPlay(() => playableRom());

    expect(canPlayNative.value).toBe(true);
    expect(canPlay.value).toBe(true);
  });

  // The shell downloads the file from the server or reads it off disk, so it
  // needs one just as the in-browser engines do.
  it("refuses native play for a rom with no file on disk", () => {
    nativeSupported.value = true;
    const { canPlay, canPlayNative } = useCanPlay(() =>
      playableRom({ has_file_on_disk: false }),
    );

    expect(canPlayNative.value).toBe(false);
    expect(canPlay.value).toBe(false);
  });

  // A bare game folder or plain archive makes js-dos panic with
  // "Broken bundle", so offering Play would hand the user a dead player.
  it("refuses js-dos for a rom that is not a bundle", () => {
    support.jsDos.mockReturnValue(true);
    support.jsDosBundle.mockReturnValue(false);
    const { canPlay, canPlayJsDos } = useCanPlay(() => playableRom());

    expect(canPlayJsDos.value).toBe(false);
    expect(canPlay.value).toBe(false);
  });

  it("refuses PICO-8 for a rom with another extension", () => {
    support.pico8.mockReturnValue(true);
    support.pico8Rom.mockReturnValue(false);
    const { canPlay, canPlayPico8 } = useCanPlay(() => playableRom());

    expect(canPlayPico8.value).toBe(false);
    expect(canPlay.value).toBe(false);
  });

  // The web player fetches each file on demand, so it cannot open an archive.
  it("refuses EasyRPG for a rom that is not an extracted game folder", () => {
    support.easyRpg.mockReturnValue(true);
    support.easyRpgGame.mockReturnValue(false);
    const { canPlay, canPlayEasyRpg } = useCanPlay(() => playableRom());

    expect(canPlayEasyRpg.value).toBe(false);
    expect(canPlay.value).toBe(false);
  });

  it("refuses Parchment for a rom without a story file", () => {
    support.parchment.mockReturnValue(true);
    const { canPlay, canPlayParchment } = useCanPlay(() => playableRom());

    expect(canPlayParchment.value).toBe(false);
    expect(canPlay.value).toBe(false);
  });

  it("stays unplayable when no engine supports the platform", () => {
    const { canPlay } = useCanPlay(() => playableRom());

    expect(canPlay.value).toBe(false);
  });

  it("re-evaluates when the rom behind the getter changes", () => {
    support.jsDos.mockReturnValue(true);
    const rom = ref(playableRom({ has_file_on_disk: false }));
    const { canPlay } = useCanPlay(() => rom.value);

    expect(canPlay.value).toBe(false);

    rom.value = playableRom();
    expect(canPlay.value).toBe(true);
  });
});

describe("useCanPlay: an installed app", () => {
  beforeEach(() => {
    useAppLaunch().enabled.value = true;
  });

  afterEach(() => {
    delete window.rommNative;
  });

  it("is offered on its own flag without making the rom playable", () => {
    const { canPlay, canPlayInApp } = useCanPlay(() => playableRom());
    expect(canPlayInApp.value).toBe(true);
    expect(canPlay.value).toBe(false);
  });

  it("stays off until the user opts in", () => {
    useAppLaunch().enabled.value = false;
    expect(useCanPlay(() => playableRom()).canPlayInApp.value).toBe(false);
  });

  it("needs a file for the app to download", () => {
    const { canPlayInApp } = useCanPlay(() =>
      playableRom({ has_file_on_disk: false }),
    );
    expect(canPlayInApp.value).toBe(false);
  });

  it("is absent in the desktop shell, even where it has no emulator", () => {
    window.rommNative = { launch: vi.fn() } as unknown as RommNativeBridge;
    expect(useCanPlay(() => playableRom()).canPlayInApp.value).toBe(false);
  });
});
