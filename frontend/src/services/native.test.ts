import { beforeEach, describe, expect, it, vi } from "vitest";
import { reactive } from "vue";
import type {
  LaunchRequest,
  PlatformSupportQuery,
  RommNativeBridge,
} from "@/types/rommNative";
import {
  canLaunchFullscreen,
  canManageEmulators,
  canPickDisc,
  canSyncSaves,
  cancelNative,
  chooseEmulatorFolder,
  fetchEmulatorOverview,
  fetchPlatformSupport,
  hasCapability,
  isNativeShell,
  launchNative,
  locateRetroArch,
  nativeErrorMessage,
  openNativeSettings,
  rescanEmulators,
  setPlatformEmulator,
} from "./native";

// The shell's own cap on a bulk query, vendored in the service under test.
const MAX_PLATFORM_QUERIES = 512;

function queries(count: number): PlatformSupportQuery[] {
  return Array.from({ length: count }, (_, i) => ({
    platformSlug: `p${i}`,
    cores: [],
  }));
}

function supported(qs: PlatformSupportQuery[]) {
  return Object.fromEntries(
    qs.map((q) => [q.platformSlug, { supported: true, emulator: "RetroArch" }]),
  );
}

function installBridge(bridge: Partial<RommNativeBridge>): void {
  window.rommNative = bridge as RommNativeBridge;
}

beforeEach(() => {
  delete window.rommNative;
  vi.spyOn(console, "error").mockImplementation(() => {});
});

describe("isNativeShell", () => {
  it("is false in an ordinary browser tab", () => {
    expect(isNativeShell()).toBe(false);
  });

  it("is false on a bridge that cannot launch", () => {
    installBridge({ shellVersion: "0.1.0" });
    expect(isNativeShell()).toBe(false);
  });
});

describe("hasCapability", () => {
  it("is false with no bridge, and on one that lists nothing", () => {
    expect(hasCapability("save-sync")).toBe(false);

    installBridge({ shellVersion: "0.1.0" });
    expect(hasCapability("save-sync")).toBe(false);
  });

  it("reads the advertised list", () => {
    installBridge({ shellVersion: "0.2.0", capabilities: ["save-sync"] });

    expect(hasCapability("save-sync")).toBe(true);
  });
});

describe("canSyncSaves", () => {
  // A shell predating save sync still launches games; its saves just stay on
  // this disk. Nothing is broken by asking it to move them.
  it("is false on a shell too old to list capabilities", () => {
    installBridge({ launch: vi.fn(), shellVersion: "0.1.0" });

    expect(canSyncSaves()).toBe(false);
  });

  it("is true once the shell advertises it", () => {
    installBridge({
      launch: vi.fn(),
      shellVersion: "0.2.0",
      capabilities: ["save-sync"],
    });

    expect(canSyncSaves()).toBe(true);
  });
});

describe("canLaunchFullscreen", () => {
  // Such a shell starts the emulator however its own configuration says, so the
  // page's switch stays the browser player's alone rather than claiming both.
  it("is false on a shell that does not advertise it", () => {
    installBridge({ launch: vi.fn(), capabilities: ["save-sync"] });

    expect(canLaunchFullscreen()).toBe(false);
  });

  it("is true once the shell advertises it", () => {
    installBridge({
      launch: vi.fn(),
      capabilities: ["launch-fullscreen"],
    });

    expect(canLaunchFullscreen()).toBe(true);
  });

  // Outside the shell there is no launch to make fullscreen.
  it("is false with no bridge at all", () => {
    expect(canLaunchFullscreen()).toBe(false);
  });
});

describe("canPickDisc", () => {
  // Such a shell boots a multi-disc set whole and changes disc in the
  // emulator's own menu, so the page's selector must not claim it.
  it("is false on a shell that does not advertise it", () => {
    installBridge({ launch: vi.fn(), capabilities: ["save-sync"] });

    expect(canPickDisc()).toBe(false);
  });

  it("is true once the shell advertises it", () => {
    installBridge({ launch: vi.fn(), capabilities: ["disc-choice"] });

    expect(canPickDisc()).toBe(true);
  });

  it("is false with no bridge at all", () => {
    expect(canPickDisc()).toBe(false);
  });
});

describe("fetchPlatformSupport — the bulk query", () => {
  it("asks in batches no larger than the shell accepts", async () => {
    const getPlatformSupportAll = vi
      .fn()
      .mockImplementation((qs: PlatformSupportQuery[]) =>
        Promise.resolve(supported(qs)),
      );
    installBridge({ getPlatformSupportAll });

    const answers = await fetchPlatformSupport(queries(1100));

    expect(getPlatformSupportAll.mock.calls.map(([qs]) => qs.length)).toEqual([
      MAX_PLATFORM_QUERIES,
      MAX_PLATFORM_QUERIES,
      1100 - MAX_PLATFORM_QUERIES * 2,
    ]);
    expect(Object.keys(answers)).toHaveLength(1100);
  });

  // The shell rejects an oversized batch whole, so one refusal must not read as
  // "no platform can be launched".
  it("keeps the batches that answered when one is refused", async () => {
    const getPlatformSupportAll = vi
      .fn()
      .mockRejectedValueOnce(new Error("too many"))
      .mockImplementation((qs: PlatformSupportQuery[]) =>
        Promise.resolve(supported(qs)),
      );
    installBridge({ getPlatformSupportAll });

    const answers = await fetchPlatformSupport(queries(600));

    expect(Object.keys(answers)).toHaveLength(600 - MAX_PLATFORM_QUERIES);
    expect(answers.p600).toBeUndefined();
  });

  it("answers nothing, rather than throwing, without a bridge", async () => {
    await expect(fetchPlatformSupport(queries(3))).resolves.toEqual({});
  });
});

describe("fetchPlatformSupport — the per-platform fallback", () => {
  it("falls back on a shell that predates the bulk method", async () => {
    const getPlatformSupport = vi
      .fn()
      .mockResolvedValue({ supported: true, emulator: "PCSX2" });
    installBridge({ getPlatformSupport });

    const answers = await fetchPlatformSupport(queries(3));

    expect(getPlatformSupport).toHaveBeenCalledTimes(3);
    expect(answers.p0).toEqual({ supported: true, emulator: "PCSX2" });
  });

  // One call per platform, so a large library would otherwise open one
  // renderer-to-main call per platform at once.
  it("bounds how many it has in flight at once", async () => {
    let inFlight = 0;
    let peak = 0;
    const getPlatformSupport = vi.fn().mockImplementation(async () => {
      inFlight += 1;
      peak = Math.max(peak, inFlight);
      await Promise.resolve();
      inFlight -= 1;
      return { supported: false };
    });
    installBridge({ getPlatformSupport });

    await fetchPlatformSupport(queries(1100));

    expect(peak).toBeLessThanOrEqual(MAX_PLATFORM_QUERIES);
  });

  it("loses only the platform that could not be answered", async () => {
    const getPlatformSupport = vi
      .fn()
      .mockRejectedValueOnce(new Error("no"))
      .mockResolvedValue({ supported: true, emulator: "RetroArch" });
    installBridge({ getPlatformSupport });

    const answers = await fetchPlatformSupport(queries(3));

    expect(answers.p0).toBeUndefined();
    expect(Object.keys(answers)).toHaveLength(2);
  });
});

describe("cancelNative", () => {
  it("reports a request the shell never received", async () => {
    installBridge({});
    await expect(cancelNative(1)).resolves.toBe(false);
  });

  it("reports a request the shell threw on", async () => {
    installBridge({ cancel: vi.fn().mockRejectedValue(new Error("nope")) });
    await expect(cancelNative(1)).resolves.toBe(false);
  });

  // Delivery, not acceptance: the shell's cancel returns silently both when it
  // knows no such launch and when the emulator has already started.
  it("reports delivery when the shell takes the request", async () => {
    installBridge({ cancel: vi.fn().mockResolvedValue(undefined) });
    await expect(cancelNative(1)).resolves.toBe(true);
  });
});

describe("openNativeSettings", () => {
  it("answers false when the shell has no settings to open", async () => {
    installBridge({});
    await expect(openNativeSettings()).resolves.toBe(false);
  });

  it("answers false when the shell could not open them", async () => {
    installBridge({
      openSettings: vi.fn().mockRejectedValue(new Error("unwritable")),
    });
    await expect(openNativeSettings()).resolves.toBe(false);
  });

  it("answers true once the shell has opened them", async () => {
    installBridge({ openSettings: vi.fn().mockResolvedValue(undefined) });
    await expect(openNativeSettings()).resolves.toBe(true);
  });
});

describe("nativeErrorMessage", () => {
  // A LaunchFailure crossing the context bridge is a plain object, not an
  // Error, and String() would render it as "[object Object]".
  it("reads the message off a rejection that is not an Error", () => {
    expect(
      nativeErrorMessage({ code: "launch-failed", message: "no core" }),
    ).toBe("no core");
  });

  it("reads the message off an Error", () => {
    expect(nativeErrorMessage(new Error("boom"))).toBe("boom");
  });

  it("falls back to the value itself when there is no message", () => {
    expect(nativeErrorMessage("plain")).toBe("plain");
  });
});

// structuredClone refuses a Vue Proxy as the context bridge does, so it stands
// in for the bridge.
describe("reactive requests", () => {
  it("probes with plain copies of reactive queries", async () => {
    const getPlatformSupportAll = vi.fn((batch: PlatformSupportQuery[]) => {
      structuredClone(batch);
      return Promise.resolve(supported(batch));
    });
    installBridge({ getPlatformSupportAll });

    const state = reactive({ cores: ["snes9x", "bsnes"] });
    const answers = await fetchPlatformSupport([
      { platformSlug: "snes", cores: state.cores },
    ]);

    expect(answers.snes?.supported).toBe(true);
    expect(getPlatformSupportAll).toHaveBeenCalledWith([
      { platformSlug: "snes", cores: ["snes9x", "bsnes"] },
    ]);
  });

  it("launches with a plain copy of a reactive request", async () => {
    const launch = vi.fn((request: LaunchRequest) => {
      structuredClone(request);
      return Promise.resolve({ romId: request.romId, emulator: "RetroArch" });
    });
    installBridge({ launch });

    const state = reactive({ cores: ["snes9x"] });
    await launchNative({
      romId: 1,
      downloadPath: "/api/roms/1/content/a.sfc",
      fileName: "a.sfc",
      platformSlug: "snes",
      cores: state.cores,
    });

    expect(launch).toHaveBeenCalledWith(
      expect.objectContaining({ romId: 1, cores: ["snes9x"] }),
    );
  });
});

describe("emulator settings", () => {
  const overview = { emulators: [], platforms: {}, canChooseFolder: false };

  it("is available only in a shell that advertises the capability", () => {
    expect(canManageEmulators()).toBe(false);
    installBridge({ launch: vi.fn(), capabilities: [] });
    expect(canManageEmulators()).toBe(false);
    installBridge({ launch: vi.fn(), capabilities: ["emulator-settings"] });
    expect(canManageEmulators()).toBe(true);
  });

  it("copies the queries to plain JSON before they cross the bridge", async () => {
    const getEmulatorOverview = vi.fn().mockResolvedValue(overview);
    installBridge({ getEmulatorOverview });
    const reactiveQueries = reactive([{ platformSlug: "snes", cores: ["a"] }]);
    await expect(fetchEmulatorOverview(reactiveQueries)).resolves.toBe(
      overview,
    );
    expect(getEmulatorOverview).toHaveBeenCalledWith([
      { platformSlug: "snes", cores: ["a"] },
    ]);
  });

  it("answers null, rather than throwing, when the shell cannot be read", async () => {
    expect(await fetchEmulatorOverview([])).toBeNull();
    installBridge({
      getEmulatorOverview: vi.fn().mockRejectedValue(new Error("boom")),
    });
    expect(await fetchEmulatorOverview([])).toBeNull();
  });

  it("saves a pick, or a reset, and says whether it worked", async () => {
    const save = vi.fn().mockResolvedValue(undefined);
    installBridge({ setPlatformEmulator: save });
    expect(
      await setPlatformEmulator("snes", { kind: "retroarch", core: "bsnes" }),
    ).toBe(true);
    expect(save).toHaveBeenCalledWith("snes", {
      kind: "retroarch",
      core: "bsnes",
    });
    expect(await setPlatformEmulator("snes", null)).toBe(true);
    expect(save).toHaveBeenLastCalledWith("snes", null);

    installBridge({
      setPlatformEmulator: vi
        .fn()
        .mockRejectedValue({ code: "invalid-request" }),
    });
    expect(await setPlatformEmulator("snes", null)).toBe(false);
  });

  it("does nothing, and says so, on a shell without the methods", async () => {
    expect(await setPlatformEmulator("snes", null)).toBe(false);
    expect(await locateRetroArch()).toBe(false);
    expect(await chooseEmulatorFolder()).toBe(false);
    await expect(rescanEmulators()).resolves.toBeUndefined();
  });

  it("reports whether a picker saved anything", async () => {
    installBridge({
      locateRetroArch: vi.fn().mockResolvedValue(true),
      chooseEmulatorFolder: vi.fn().mockResolvedValue(false),
    });
    expect(await locateRetroArch()).toBe(true);
    expect(await chooseEmulatorFolder()).toBe(false);
  });

  it("treats a picker that fails as one that saved nothing", async () => {
    installBridge({
      locateRetroArch: vi.fn().mockRejectedValue(new Error("boom")),
      chooseEmulatorFolder: vi.fn().mockRejectedValue(new Error("boom")),
      rescanEmulators: vi.fn().mockRejectedValue(new Error("boom")),
    });
    expect(await locateRetroArch()).toBe(false);
    expect(await chooseEmulatorFolder()).toBe(false);
    await expect(rescanEmulators()).resolves.toBeUndefined();
  });
});
