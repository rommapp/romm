import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  playTooltip,
  usePlatformPlayable,
  usePlatformPlayableChecker,
} from "./index";

// Controllable stubs. Each test builds a fresh composable after setting these,
// because the values are plain objects and computeds cache.
const ejsSlugs = new Set<string>();
const ruffleSlugs = new Set<string>();
const dosboxSlugs = new Set<string>();
const jsDosSlugs = new Set<string>();
const pico8Slugs = new Set<string>();
const easyRpgSlugs = new Set<string>();
const parchmentSlugs = new Set<string>();
const streamContainers = new Map<string, { label: string; emulator: string }>();
const streamingEnabled = { value: true };
const canPlayInBrowser = { value: true };

vi.mock("@/utils", () => ({
  isEJSEmulationSupported: (slug: string) => ejsSlugs.has(slug),
  isJsDosEmulationSupported: (slug: string) => jsDosSlugs.has(slug),
  isPico8EmulationSupported: (slug: string) => pico8Slugs.has(slug),
  isEasyRpgEmulationSupported: (slug: string) => easyRpgSlugs.has(slug),
  isParchmentEmulationSupported: (slug: string) => parchmentSlugs.has(slug),
  isRuffleEmulationSupported: (slug: string) => ruffleSlugs.has(slug),
  getSupportedEJSCores: (slug: string) =>
    dosboxSlugs.has(slug) ? ["dosbox_pure"] : ["snes9x"],
  resolvePlatformSlug: (slug: string) => slug,
}));
// The composable takes the heartbeat through storeToRefs (so the store's ref
// is literally named `value`) but reads configStore.config directly.
vi.mock("@/stores/heartbeat", () => ({
  default: () => ({ value: { value: {} } }),
}));
vi.mock("@/stores/config", () => ({
  default: () => ({ config: { PLATFORMS_VERSIONS: {} } }),
}));
// Native support is a property of the machine the page is open on, so it is a
// knob here like the others. `support` is read only to make the returned
// function rebuild when the probe lands.
const nativeSlugs = new Set<string>();
vi.mock("@/stores/native", () => ({
  useNativeStore: () => ({
    support: {},
    isSupportedPlatform: (slug: string | null | undefined) =>
      Boolean(slug) && nativeSlugs.has(slug as string),
  }),
}));
// A Pinia setup store unwraps its refs on the instance, so `config` here is
// the plain object the composable reads, not a ref.
function mockContainerFor(slug: string | null | undefined) {
  return streamingEnabled.value && slug
    ? (streamContainers.get(slug) ?? null)
    : null;
}

vi.mock("@/islands/streaming/store", () => ({
  useStreamingStore: () => ({
    config: { enabled: streamingEnabled.value, containers: [] },
    containerForPlatform: mockContainerFor,
    containerLabelForPlatform: (slug: string | null | undefined) => {
      const container = mockContainerFor(slug);
      return container ? container.label || container.emulator || null : null;
    },
  }),
}));
// storeToRefs would reject the plain objects above; the composable only needs
// the `.value` handle it hands back.
vi.mock("pinia", async (importOriginal) => {
  const actual = await importOriginal<typeof import("pinia")>();
  return { ...actual, storeToRefs: (store: unknown) => store };
});
vi.mock("@/composables/useCan", () => ({
  useCan: () => canPlayInBrowser,
}));
vi.mock("@/locales", () => ({
  default: {
    global: {
      t: (key: string, params?: Record<string, unknown>) =>
        params ? `${key}:${JSON.stringify(params)}` : key,
    },
  },
}));

beforeEach(() => {
  nativeSlugs.clear();
  ejsSlugs.clear();
  ruffleSlugs.clear();
  dosboxSlugs.clear();
  jsDosSlugs.clear();
  pico8Slugs.clear();
  easyRpgSlugs.clear();
  parchmentSlugs.clear();
  streamContainers.clear();
  streamingEnabled.value = true;
  canPlayInBrowser.value = true;
});

describe("usePlatformPlayable", () => {
  it("names Parchment for the platforms it runs", () => {
    parchmentSlugs.add("glulx");
    const { emulator, mode } = usePlatformPlayable(() => "glulx");
    expect(emulator.value).toBe("parchment");
    expect(mode.value).toBe("browser");
  });

  it("resolves browser-only as browser", () => {
    ejsSlugs.add("snes");
    const { mode, playable } = usePlatformPlayable(() => "snes");
    expect(mode.value).toBe("browser");
    expect(playable.value).toBe(true);
  });

  it("resolves PICO-8 as a browser player", () => {
    pico8Slugs.add("pico");
    const { mode, emulator } = usePlatformPlayable(() => "pico");
    expect(mode.value).toBe("browser");
    expect(emulator.value).toBe("pico8");
  });

  it("resolves EasyRPG as a browser player", () => {
    easyRpgSlugs.add("rpg-maker");
    const { mode, emulator } = usePlatformPlayable(() => "rpg-maker");
    expect(mode.value).toBe("browser");
    expect(emulator.value).toBe("easyrpg");
  });

  it("resolves streaming-only as stream and carries the container label", () => {
    streamContainers.set("ps2", { label: "PCSX2", emulator: "pcsx2" });
    const { mode, playable, streamLabel } = usePlatformPlayable(() => "ps2");
    expect(mode.value).toBe("stream");
    expect(playable.value).toBe(false);
    expect(streamLabel.value).toBe("PCSX2");
  });

  it("resolves both when the platform runs in browser and streams", () => {
    ejsSlugs.add("snes");
    streamContainers.set("snes", { label: "RetroArch", emulator: "retroarch" });
    const { mode } = usePlatformPlayable(() => "snes");
    expect(mode.value).toBe("both");
  });

  it("resolves neither as null", () => {
    const { mode } = usePlatformPlayable(() => "xbox");
    expect(mode.value).toBeNull();
  });

  it("falls back to the emulator name when the container has no label", () => {
    streamContainers.set("xbox", { label: "", emulator: "xemu" });
    const { streamLabel } = usePlatformPlayable(() => "xbox");
    expect(streamLabel.value).toBe("xemu");
  });

  it("reports nothing streamable when streaming is disabled", () => {
    streamingEnabled.value = false;
    streamContainers.set("ps2", { label: "PCSX2", emulator: "pcsx2" });
    const { mode, streamLabel } = usePlatformPlayable(() => "ps2");
    expect(streamLabel.value).toBeNull();
    expect(mode.value).toBeNull();
  });

  it("drops the browser engine without the in-browser play grant", () => {
    canPlayInBrowser.value = false;
    ejsSlugs.add("psx");
    streamContainers.set("psx", {
      label: "DuckStation",
      emulator: "duckstation",
    });
    const { mode, emulator, playable } = usePlatformPlayable(() => "psx");
    expect(emulator.value).toBeNull();
    expect(playable.value).toBe(false);
    expect(mode.value).toBe("stream");
  });
});

describe("usePlatformPlayableChecker", () => {
  it("reports a platform the desktop shell can launch", () => {
    // PS2 has no in-browser core and no container, and is still playable
    // inside the shell, which is what the platform index has to sort on.
    nativeSlugs.add("ps2");
    const { isPlayable, isStreamable, isNativeSupported } =
      usePlatformPlayableChecker();

    expect(isPlayable.value("ps2")).toBe(false);
    expect(isStreamable.value("ps2")).toBe(false);
    expect(isNativeSupported.value("ps2")).toBe(true);
    expect(isNativeSupported.value("snes")).toBe(false);
    expect(isNativeSupported.value(null)).toBe(false);
  });

  it("agrees with the reactive form for the same slug", () => {
    ejsSlugs.add("snes");
    streamContainers.set("ps2", { label: "PCSX2", emulator: "pcsx2" });
    const { isStreamable } = usePlatformPlayableChecker();

    // The sort comparators read the batch form and the tiles read the
    // reactive one, so a slug that disagrees between them shows a badge the
    // grouping contradicts.
    for (const slug of ["ps2", "snes"]) {
      const { mode } = usePlatformPlayable(() => slug);
      expect(isStreamable.value(slug)).toBe(
        mode.value === "stream" || mode.value === "both",
      );
    }
    expect(isStreamable.value("ps2")).toBe(true);
    expect(isStreamable.value("snes")).toBe(false);
  });

  it("reports nothing streamable when streaming is disabled", () => {
    streamingEnabled.value = false;
    streamContainers.set("ps2", { label: "PCSX2", emulator: "pcsx2" });
    const { isStreamable } = usePlatformPlayableChecker();
    expect(isStreamable.value("ps2")).toBe(false);
  });

  it("reports nothing playable without the in-browser play grant", () => {
    canPlayInBrowser.value = false;
    ejsSlugs.add("snes");
    const { isPlayable, getEmulator } = usePlatformPlayableChecker();
    expect(isPlayable.value("snes")).toBe(false);
    expect(getEmulator.value("snes")).toBeNull();
  });
});

describe("playTooltip", () => {
  it("names the browser engine", () => {
    expect(playTooltip("browser", "ruffle", null)).toBe(
      "platform.playable-browser-ruffle",
    );
    expect(playTooltip("browser", "dosbox", null)).toBe(
      "platform.playable-browser-dosbox",
    );
    expect(playTooltip("browser", "pico8", null)).toBe(
      "platform.playable-browser-pico8",
    );
    expect(playTooltip("browser", "easyrpg", null)).toBe(
      "platform.playable-browser-easyrpg",
    );
    expect(playTooltip("browser", "emulatorjs", null)).toBe(
      "platform.playable-browser-emulatorjs",
    );
  });

  it("interpolates the container label for the streaming modes", () => {
    expect(playTooltip("stream", null, "PCSX2")).toBe(
      'platform.playable-stream:{"label":"PCSX2"}',
    );
    expect(playTooltip("both", "emulatorjs", "RetroArch")).toBe(
      'platform.playable-both:{"label":"RetroArch"}',
    );
  });

  it("has a message for a platform with no way to play", () => {
    expect(playTooltip(null, null, null)).toBe("platform.playable-none");
  });
});
