import { describe, expect, it } from "vitest";
import type {
  EmulatorOption,
  PlatformEmulatorOverview,
} from "@/types/rommNative";
import {
  availabilityKey,
  choiceForOption,
  explain,
  isCustomized,
  needsAttention,
  optionName,
  statusOf,
} from "./emulatorSettings";

const core = (
  name: string,
  availability: EmulatorOption["availability"] = "installed",
): EmulatorOption => ({
  id: `retroarch:${name}`,
  kind: "retroarch",
  label: "RetroArch",
  core: name,
  availability,
});

const pcsx2: EmulatorOption = {
  id: "standalone:pcsx2",
  kind: "standalone",
  label: "PCSX2",
  emulatorId: "pcsx2",
  availability: "installed",
};

function overview(
  patch: Partial<PlatformEmulatorOverview>,
): PlatformEmulatorOverview {
  return {
    source: "auto",
    selected: core("snes9x"),
    chosen: null,
    options: [core("snes9x")],
    why: "",
    ...patch,
  };
}

describe("optionName", () => {
  it("names a core under RetroArch and a standalone emulator on its own", () => {
    expect(optionName(core("snes9x"))).toBe("RetroArch (snes9x)");
    expect(optionName(pcsx2)).toBe("PCSX2");
  });
});

describe("choiceForOption", () => {
  it("carries an id and never a path", () => {
    expect(choiceForOption(core("bsnes"))).toEqual({
      kind: "retroarch",
      core: "bsnes",
    });
    expect(choiceForOption(pcsx2)).toEqual({
      kind: "standalone",
      emulatorId: "pcsx2",
    });
  });

  it("gives nothing for an option that names neither", () => {
    expect(
      choiceForOption({
        id: "retroarch:",
        kind: "retroarch",
        label: "RetroArch",
        availability: "installed",
      }),
    ).toBeNull();
  });
});

describe("explain", () => {
  it("explains Auto on an installed core, a core to download, and a standalone", () => {
    expect(explain(overview({})).key).toBe(
      "settings.desktop-emulators-why-auto-core",
    );
    expect(
      explain(overview({ selected: core("snes9x", "downloadable") })).key,
    ).toBe("settings.desktop-emulators-why-auto-core-download");
    expect(explain(overview({ selected: pcsx2 }))).toEqual({
      key: "settings.desktop-emulators-why-auto-standalone",
      params: { emulator: "PCSX2" },
    });
  });

  it("explains a pick, and a pick that is waiting on an install", () => {
    const chosen = overview({
      source: "chosen",
      chosen: "retroarch:snes9x",
    });
    expect(explain(chosen).key).toBe("settings.desktop-emulators-why-chosen");

    const waiting = overview({
      source: "chosen",
      chosen: "standalone:pcsx2",
      selected: core("play"),
      options: [{ ...pcsx2, availability: "missing" }, core("play")],
    });
    expect(explain(waiting)).toEqual({
      key: "settings.desktop-emulators-why-chosen-waiting",
      params: { wanted: "PCSX2", using: "RetroArch (play)" },
    });
  });

  it("tells a row for the platform apart from a catch-all row", () => {
    const row = overview({
      source: "config-row",
      selected: null,
      rowLabel: "Flycast",
      options: [],
    });
    expect(explain(row).key).toBe("settings.desktop-emulators-why-config-row");
    const catchAll = overview({
      source: "config-row",
      selected: null,
      rowLabel: "Mine",
    });
    expect(explain(catchAll).key).toBe(
      "settings.desktop-emulators-why-catch-all",
    );
  });

  it("says nothing can launch a platform with nothing selected", () => {
    expect(explain(overview({ source: "none", selected: null })).key).toBe(
      "settings.desktop-emulators-why-none",
    );
  });
});

describe("statusOf", () => {
  it("reads Ready, Downloads and Needs install off the selected option", () => {
    expect(statusOf(overview({})).tone).toBe("success");
    expect(
      statusOf(overview({ selected: core("snes9x", "downloadable") })).tone,
    ).toBe("info");
    expect(
      statusOf(overview({ selected: core("snes9x", "missing") })).tone,
    ).toBe("warning");
  });

  it("keeps a waiting pick on Needs install even though something runs", () => {
    const waiting = overview({
      source: "chosen",
      chosen: "standalone:pcsx2",
      selected: core("play"),
    });
    expect(statusOf(waiting).key).toBe(
      "settings.desktop-emulators-status-needs-install",
    );
    expect(needsAttention(waiting)).toBe(true);
  });

  it("calls a config row Custom and does not flag it", () => {
    const row = overview({ source: "config-row", selected: null });
    expect(statusOf(row).tone).toBe("neutral");
    expect(needsAttention(row)).toBe(false);
  });

  it("flags a platform nothing can launch", () => {
    expect(needsAttention(overview({ source: "none", selected: null }))).toBe(
      true,
    );
  });
});

describe("isCustomized", () => {
  it("is true for a pick or a row, false for Auto", () => {
    expect(isCustomized(overview({}))).toBe(false);
    expect(isCustomized(overview({ source: "chosen" }))).toBe(true);
    expect(isCustomized(overview({ source: "config-row" }))).toBe(true);
  });
});

describe("availabilityKey", () => {
  it("only has something to say about an option that is not installed", () => {
    expect(availabilityKey(core("a"))).toBeNull();
    expect(availabilityKey(core("a", "downloadable"))).toBe(
      "settings.desktop-emulators-availability-downloadable",
    );
    expect(availabilityKey(core("a", "missing"))).toBe(
      "settings.desktop-emulators-availability-missing",
    );
  });
});
