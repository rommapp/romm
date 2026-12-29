import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { ChannelSchema } from "@/__generated__";
import {
  channelFixture,
  snapshotFixture,
  bankStateFixture,
  ownDevice,
} from "@/app/islands/snapshots/fixtures";
import { saveFixture } from "@/app/utils/assets.fixtures";
import SnapshotViewer, { type ViewerTarget } from "./SnapshotViewer.vue";

vi.mock("vue-i18n");
vi.mock(
  "@/app/islands/streaming/store",
  () => import("@/app/test-utils/streamingStore"),
);

const RDrawer = {
  template: `<div><slot name="header" /><slot /><slot name="footer" /></div>`,
};
const RMenu = {
  template: `<div class="menu"><slot name="activator" :props="{}" /><slot /></div>`,
};

function mountViewer(
  target: ViewerTarget,
  saveOverTargets: ChannelSchema[] = [],
  playableCores: string[] = [],
  canStream = false,
) {
  return mount(SnapshotViewer, {
    props: { target, saveOverTargets, playableCores, canStream },
    global: { stubs: { RDrawer, RMenu, RImage: true, RTooltip: true } },
  });
}

/** A button or menu item, by its visible text or, for icon buttons, its aria-label. */
function button(wrapper: ReturnType<typeof mountViewer>, key: string) {
  return wrapper
    .findAll("button, [role=menuitem]")
    .find((b) => b.text() === key || b.attributes("aria-label") === key);
}

function primaryLabel(wrapper: ReturnType<typeof mountViewer>) {
  return wrapper.find(".r-snapshot-viewer__primary").text();
}

/** The details list, each label mapped to its value cell. */
function detailRows(wrapper: ReturnType<typeof mountViewer>) {
  const labels = wrapper.findAll("dt").map((dt) => dt.text());
  const values = wrapper.findAll("dd");
  return Object.fromEntries(labels.map((l, i) => [l, values[i]!]));
}

const older = snapshotFixture({ id: 40 });

describe("SnapshotViewer", () => {
  it("offers restore and pin on an older snapshot of an own channel", async () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: older,
    });

    await button(wrapper, "channels.restore")?.trigger("click");
    await button(wrapper, "channels.pin")?.trigger("click");

    expect(wrapper.emitted("restore")).toHaveLength(1);
    expect(wrapper.emitted("togglePin")).toHaveLength(1);
  });

  it("leads with play when the browser can run the snapshot", async () => {
    const wrapper = mountViewer(
      { kind: "snapshot", channel: channelFixture(), snapshot: older },
      [],
      ["snes9x"],
    );

    await wrapper.find(".r-snapshot-viewer__primary").trigger("click");

    expect(primaryLabel(wrapper)).toBe("channels.play-from-here");
    expect(wrapper.emitted("play")).toEqual([[null]]);
  });

  it("leads with stream when canStream is true and no browser core can run the snapshot", async () => {
    const wrapper = mountViewer(
      { kind: "snapshot", channel: channelFixture(), snapshot: older },
      [],
      [],
      true,
    );

    expect(primaryLabel(wrapper)).toBe("channels.stream-from-here");
    await wrapper.find(".r-snapshot-viewer__primary").trigger("click");
    expect(wrapper.emitted("stream")).toHaveLength(1);
  });

  it("offers stream alongside play when both browser and streaming are available", async () => {
    const wrapper = mountViewer(
      { kind: "snapshot", channel: channelFixture(), snapshot: older },
      [],
      ["snes9x"],
      true,
    );

    expect(primaryLabel(wrapper)).toBe("channels.play-from-here");
    const streamBtn = button(wrapper, "channels.stream-from-here");
    expect(streamBtn).toBeDefined();
    await streamBtn!.trigger("click");
    expect(wrapper.emitted("stream")).toHaveLength(1);
  });

  it("plays a bank state only in a core the browser runs", async () => {
    const snapshot = snapshotFixture({
      states: {
        snes9x: { auto: bankStateFixture("a1b2", { id: 7 }) },
        bsnes: { auto: bankStateFixture("c3d4", { id: 8 }) },
      },
    });
    const wrapper = mountViewer(
      { kind: "snapshot", channel: channelFixture(), snapshot },
      [],
      ["snes9x"],
    );

    const plays = wrapper.findAll(".r-snapshot-viewer__slot-play");
    await plays[0]?.trigger("click");

    expect(plays).toHaveLength(1);
    expect(wrapper.emitted("play")).toEqual([[7]]);
  });

  it("offers no play for a neutral save without a state the browser runs", () => {
    const snapshot = snapshotFixture({
      save: { ...snapshotFixture().save!, format: "neutral" },
      states: {},
    });
    const wrapper = mountViewer(
      { kind: "snapshot", channel: channelFixture(), snapshot },
      [],
      ["snes9x"],
    );

    expect(button(wrapper, "channels.play-from-here")).toBeUndefined();
  });

  it("offers no play on another user's channel", () => {
    const wrapper = mountViewer(
      {
        kind: "snapshot",
        channel: channelFixture({ is_own: false, is_public: true }),
        snapshot: older,
      },
      [],
      ["snes9x"],
    );

    expect(button(wrapper, "channels.play-from-here")).toBeUndefined();
    expect(wrapper.find(".r-snapshot-viewer__slot-play").exists()).toBe(false);
  });

  it("leads with restore on an older snapshot", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: older,
    });

    expect(primaryLabel(wrapper)).toBe("channels.restore");
  });

  it("leads with download on the current snapshot, which has nothing to restore", () => {
    const channel = channelFixture();
    const wrapper = mountViewer({
      kind: "snapshot",
      channel,
      snapshot: channel.current ?? older,
    });

    expect(button(wrapper, "channels.restore")).toBeUndefined();
    expect(primaryLabel(wrapper)).toBe("channels.download");
  });

  it("removes one bank slot by core and slot", async () => {
    const channel = channelFixture();
    const wrapper = mountViewer({
      kind: "snapshot",
      channel,
      snapshot: snapshotFixture({
        states: {
          snes9x: {
            auto: bankStateFixture("a1"),
            "3": bankStateFixture("b22"),
          },
        },
      }),
    });

    const remove = wrapper
      .findAll("button")
      .filter((b) =>
        b.attributes("aria-label")?.startsWith("channels.remove-state-named"),
      );
    expect(remove).toHaveLength(2);
    await remove[0]?.trigger("click");

    expect(wrapper.emitted("removeState")?.[0]).toEqual(["snes9x", "auto"]);
  });

  it("lists the auto slot first, then numbered slots in order", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: snapshotFixture({
        states: {
          snes9x: {
            "10": bankStateFixture("a1"),
            "2": bankStateFixture("b22"),
            auto: bankStateFixture("c333"),
          },
        },
      }),
    });

    expect(
      wrapper.findAll(".r-snapshot-viewer__slot-name").map((n) => n.text()),
    ).toEqual([
      "channels.slot-auto",
      'channels.slot-n:{"slot":"2"}',
      'channels.slot-n:{"slot":"10"}',
    ]);
  });

  it("leaves another user's private channel read-only", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture({ is_own: false, is_public: false }),
      snapshot: older,
    });

    expect(button(wrapper, "channels.restore")).toBeUndefined();
    expect(button(wrapper, "channels.pin")).toBeUndefined();
    expect(
      wrapper.find('[aria-label^="channels.remove-state-named"]').exists(),
    ).toBe(false);
    expect(button(wrapper, "channels.fork")).toBeDefined();
    expect(button(wrapper, "channels.download")).toBeDefined();
  });

  it("lets anyone restore into or pin from a shared channel", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture({ is_own: false, is_public: true }),
      snapshot: older,
    });

    expect(button(wrapper, "channels.restore")).toBeDefined();
    expect(button(wrapper, "channels.pin")).toBeDefined();
  });

  it("marks a snapshot another user pinned as pinned", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture({ is_own: false, is_public: true }),
      snapshot: { ...older, is_pinned: false, pin_count: 1 },
    });

    expect(wrapper.text()).toContain("channels.pinned");
    expect(button(wrapper, "channels.pin")).toBeDefined();
  });

  it("offers save-over only when another channel shares the file", async () => {
    const target: ViewerTarget = {
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: older,
    };
    const saveOver = 'channels.save-over-named:{"label":"Speedrun"}';
    expect(button(mountViewer(target), saveOver)).toBeUndefined();

    const other = channelFixture({ id: "other", label: "Speedrun" });
    const wrapper = mountViewer(target, [other]);
    await button(wrapper, saveOver)?.trigger("click");

    expect(wrapper.emitted("saveOver")?.[0]).toEqual([other]);
  });

  it("explains an empty hardcore bank", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture({ is_hardcore: true }),
      snapshot: snapshotFixture({ is_hardcore: true, states: {} }),
    });

    expect(wrapper.text()).toContain("channels.hardcore-no-states");
  });

  it("turns an own legacy save into a snapshot", async () => {
    const wrapper = mountViewer({
      kind: "save",
      channel: channelFixture(),
      save: saveFixture({ id: 9, slot: "autosave" }),
    });

    await button(wrapper, "channels.make-snapshot")?.trigger("click");

    expect(wrapper.emitted("makeSnapshot")).toHaveLength(1);
  });

  it("downloads the save a snapshot holds", async () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: older,
    });

    await button(wrapper, "channels.download")?.trigger("click");

    expect(wrapper.emitted("download")?.[0]).toEqual([
      older.save?.download_path,
      older.save?.file_name,
    ]);
  });

  it("shows the save's untagged name and size, with the stored name on hover", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: older,
    });

    const file = detailRows(wrapper)["channels.file"]!;
    expect(file.text()).toBe("save.srm · 8 KB");
    expect(file.findComponent({ name: "RTooltip" }).props("text")).toBe(
      older.save?.file_name,
    );
  });

  it("strips the datetime tag from a legacy save's name", () => {
    const wrapper = mountViewer({
      kind: "save",
      channel: channelFixture(),
      save: saveFixture({
        file_name: "Game [2026-01-01_00-00-00].srm",
        file_size_bytes: 2048,
      }),
    });

    expect(detailRows(wrapper)["channels.file"]?.text()).toBe(
      "Game.srm · 2 KB",
    );
  });

  it.each([
    [
      "with its emulator and versions",
      {
        emulator: "libretro",
        emulator_version: "1.19",
        core: "mupen64plus_next",
        core_version: "2.6",
      },
      null,
      "mupen64plus_next 2.6 (libretro 1.19)",
    ],
    [
      "once when it is its own emulator, keeping a version",
      {
        emulator: "mgba",
        emulator_version: "0.10.3",
        core: "mGBA",
        core_version: null,
      },
      null,
      "mGBA 0.10.3",
    ],
    [
      "and its emulator by their display names",
      {
        emulator: "retroarch",
        emulator_version: "1.19",
        core: "play",
        core_version: null,
      },
      null,
      "Play! (RetroArch 1.19)",
    ],
    [
      "by the snapshot's emulator, without the save's version",
      { emulator: null, emulator_version: "1.19" },
      "argosy",
      "argosy",
    ],
  ])("names the core %s", (_, saveFields, emulator, expected) => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: snapshotFixture({
        save: { ...older.save!, ...saveFields },
        ...(emulator && { emulator }),
      }),
    });

    expect(detailRows(wrapper)["channels.core"]?.text()).toBe(expected);
  });

  it("offers no hover name when the save carries no datetime tag", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: snapshotFixture({
        save: { ...older.save!, file_name: "save.srm" },
      }),
    });

    const file = detailRows(wrapper)["channels.file"]!;
    expect(file.findComponent({ name: "RTooltip" }).exists()).toBe(false);
    expect(file.attributes("tabindex")).toBeUndefined();
  });

  it("falls back to the snapshot's emulator without a save", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: snapshotFixture({ save: null, emulator: "libretro" }),
    });

    const rows = detailRows(wrapper);
    expect(rows["channels.core"]?.text()).toBe("libretro");
    expect(rows["channels.file"]).toBeUndefined();
  });

  it("lists every device that holds the snapshot", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: snapshotFixture({
        held_by: [
          { device: ownDevice, synced_at: older.created_at },
          {
            device: { ...ownDevice, id: "deck", name: "Deck" },
            synced_at: older.created_at,
          },
        ],
      }),
    });

    const lines = detailRows(wrapper)["channels.held-by"]!.text().split("\n");
    expect(lines).toHaveLength(2);
    expect(lines[0]).toMatch(/^Odin 3 · .+ ago$/);
    expect(lines[1]).toMatch(/^Deck · /);
  });

  it("shows when the snapshot was saved and leaves out rows with no value", () => {
    const wrapper = mountViewer({
      kind: "snapshot",
      channel: channelFixture(),
      snapshot: snapshotFixture({
        parent_snapshot_id: null,
        emulator: null,
        save: { ...older.save!, emulator: null, core: null },
        held_by: [],
      }),
    });

    const rows = detailRows(wrapper);
    expect(rows["channels.saved"]?.text()).toBe(
      new Date(older.created_at).toLocaleString("en-US"),
    );
    expect(rows["channels.parent"]).toBeUndefined();
    expect(rows["channels.core"]).toBeUndefined();
    expect(rows["channels.held-by"]).toBeUndefined();
  });
});
