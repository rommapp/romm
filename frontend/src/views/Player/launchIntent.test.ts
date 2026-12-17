import { describe, expect, it } from "vitest";
import type { SaveSchema, StateSchema } from "@/__generated__";
import { saveFixture, stateFixture } from "@/utils/assets.fixtures";
import { firmwareFixture } from "@/utils/firmware.fixtures";
import { existingSlot, NEW_SLOT_CHOICE } from "@/utils/saveSlots";
import {
  isLaunchIntent,
  launchIntentFor,
  resolveLaunchIntent,
  type LaunchIntent,
  type LaunchOptions,
  type LaunchSelection,
} from "./launchIntent";
import type { ResumeSelection } from "./resumeSelection";

function makeSave(overrides: Partial<SaveSchema> = {}): SaveSchema {
  return saveFixture({
    id: 3,
    file_name: "3.srm",
    slot: "slot-2",
    ...overrides,
  });
}

function makeState(overrides: Partial<StateSchema> = {}): StateSchema {
  return stateFixture({
    id: 5,
    file_name: "5.state",
    emulator: "snes9x",
    ...overrides,
  });
}

const save = makeSave();
const state = makeState();
const firmware = firmwareFixture({ id: 12, file_name: "bios.bin" });

const OPTIONS: LaunchOptions = {
  saves: [save],
  states: [state],
  firmware: [firmware],
};

const CHANNEL_ID = "0192f1c4-0000-7000-8000-000000000001";

const SELECTION: LaunchSelection = {
  resume: { save, state: null },
  firmware,
  slot: existingSlot("slot-2"),
  customSlot: "",
  channelId: CHANNEL_ID,
  snapshotId: 30,
};

const INTENT: LaunchIntent = {
  saveId: 3,
  stateId: null,
  firmwareId: 12,
  slot: existingSlot("slot-2"),
  customSlot: "",
  channelId: CHANNEL_ID,
  snapshotId: 30,
};

const EMPTY: LaunchSelection = {
  resume: { save: null, state: null },
  firmware: null,
  slot: { kind: "new" },
  customSlot: "my slot",
  channelId: null,
  snapshotId: null,
};

describe("launchIntentFor", () => {
  it("names the selection by id", () => {
    expect(launchIntentFor(SELECTION)).toEqual(INTENT);
  });

  it("names a state pick over a save", () => {
    expect(
      launchIntentFor({ ...SELECTION, resume: { save: null, state } }),
    ).toEqual({ ...INTENT, saveId: null, stateId: 5 });
  });

  it("carries a cleared selection", () => {
    expect(launchIntentFor(EMPTY)).toEqual({
      saveId: null,
      stateId: null,
      firmwareId: null,
      slot: { kind: "new" },
      customSlot: "my slot",
      channelId: null,
      snapshotId: null,
    });
  });
});

describe("resolveLaunchIntent", () => {
  it("round-trips a selection through its intent", () => {
    expect(resolveLaunchIntent(launchIntentFor(SELECTION), OPTIONS)).toEqual(
      SELECTION,
    );
  });

  it("round-trips a cleared selection", () => {
    expect(resolveLaunchIntent(launchIntentFor(EMPTY), OPTIONS)).toEqual(EMPTY);
  });

  // A save deleted from another tab, or a state the reloaded core cannot read,
  // is simply not offered any more.
  const dropped: [keyof ResumeSelection, LaunchIntent][] = [
    ["save", { ...INTENT, saveId: 99 }],
    ["state", { ...INTENT, saveId: null, stateId: 99 }],
  ];
  it.each(dropped)("drops a %s that is no longer offered", (key, intent) => {
    expect(resolveLaunchIntent(intent, OPTIONS).resume[key]).toBeNull();
  });

  it("drops firmware that is no longer offered", () => {
    expect(
      resolveLaunchIntent({ ...INTENT, firmwareId: 99 }, OPTIONS).firmware,
    ).toBeNull();
  });

  it("keeps the slot the session writes to", () => {
    const resolved = resolveLaunchIntent(
      { ...INTENT, slot: NEW_SLOT_CHOICE, customSlot: "speedrun" },
      OPTIONS,
    );

    expect(resolved.slot).toEqual(NEW_SLOT_CHOICE);
    expect(resolved.customSlot).toBe("speedrun");
  });
});

describe("isLaunchIntent", () => {
  it("accepts what the view stores", () => {
    expect(isLaunchIntent(INTENT)).toBe(true);
  });

  it("accepts a cleared selection", () => {
    expect(isLaunchIntent(launchIntentFor(EMPTY))).toBe(true);
  });

  it.each([
    ["nothing", null],
    ["another shape", { core: "snes9x" }],
    ["a string id", { ...INTENT, saveId: "3" }],
    ["a numeric channel id", { ...INTENT, channelId: 42 }],
    ["a missing channel id", { ...INTENT, channelId: undefined }],
    ["a string snapshot id", { ...INTENT, snapshotId: "30" }],
    ["a bare slot name", { ...INTENT, slot: "slot-2" }],
    ["a missing slot name", { ...INTENT, customSlot: undefined }],
  ])("rejects %s", (_label, value) => {
    expect(isLaunchIntent(value)).toBe(false);
  });
});
