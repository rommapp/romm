import { flushPromises, mount } from "@vue/test-utils";
import { AxiosError, type InternalAxiosRequestConfig } from "axios";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { SaveSchema, SnapshotSchema } from "@/__generated__";
import AssetList from "@/app/components/shared/AssetList.vue";
import ChannelFan from "@/app/islands/snapshots/components/ChannelFan.vue";
import ChannelTile from "@/app/islands/snapshots/components/ChannelTile.vue";
import ChannelTimeline from "@/app/islands/snapshots/components/ChannelTimeline.vue";
import SnapshotCard from "@/app/islands/snapshots/components/SnapshotCard.vue";
import {
  channelFixture,
  snapshotFixture,
} from "@/app/islands/snapshots/fixtures";
import { saveFixture } from "@/app/utils/assets.fixtures";
import { RSegmentedControl } from "@/lib";
import StreamSavePicker, { type StreamSavePick } from "./StreamSavePicker.vue";

const mocks = vi.hoisted(() => ({
  getChannelHistory: vi.fn(),
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown> | number) => {
      if (typeof params === "object" && params) {
        if ("emulator" in params) return `${key}:${String(params.emulator)}`;
        if ("error" in params) return `${key}:${String(params.error)}`;
      }
      return key;
    },
  }),
}));

vi.mock("@/app/composables/useDeviceLabel", () => ({
  useDeviceLabel: () => () => "Browser",
}));

vi.mock("@/app/islands/snapshots/api", () => ({
  default: { getChannelHistory: mocks.getChannelHistory },
}));

vi.mock("@/app/islands/streaming/store", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/app/islands/streaming/store")>()),
  useStreamingStore: () => ({
    emulatorLabel: (emu: string | null | undefined) =>
      emu === "pcsx2" ? "PCSX2" : (emu ?? ""),
  }),
}));

function makeSnapshot(
  id: number,
  fileName: string,
  over: Partial<SnapshotSchema> = {},
  saveOver: Partial<NonNullable<SnapshotSchema["save"]>> = {},
): SnapshotSchema {
  const base = snapshotFixture({ id, ...over });
  return {
    ...base,
    save: base.save
      ? {
          ...base.save,
          id: id * 10,
          file_name: fileName,
          emulator: "retroarch",
          ...saveOver,
        }
      : null,
  };
}

function mountPicker(
  props: {
    lanes?: ReturnType<typeof channelFixture>[];
    legacySaves?: SaveSchema[];
    selected?: StreamSavePick | null;
    emulator?: string | null;
    importsSaves?: boolean;
    missingSaveIds?: Set<number>;
  } = {},
) {
  return mount(StreamSavePicker, {
    props: {
      lanes: props.lanes ?? [],
      legacySaves: props.legacySaves ?? [],
      selected: props.selected ?? null,
      emulator: props.emulator ?? "retroarch",
      importsSaves: props.importsSaves ?? false,
      missingSaveIds: props.missingSaveIds ?? new Set<number>(),
    },
    global: {
      stubs: {
        AssetList: true,
        RIcon: true,
        RImage: true,
      },
    },
  });
}

describe("StreamSavePicker", () => {
  beforeEach(() => {
    mocks.getChannelHistory.mockReset();
  });

  it("renders ChannelTiles in tiles view and emits a lane pick on click", async () => {
    const laneA = channelFixture({
      id: "lane-a",
      label: "default",
      snapshot_count: 1,
      current: makeSnapshot(11, "game [retroarch].saves.zip"),
    });
    const laneB = channelFixture({
      id: "lane-b",
      label: "speedrun",
      snapshot_count: 1,
      current: makeSnapshot(12, "game [retroarch].saves.zip"),
    });

    const wrapper = mountPicker({
      lanes: [laneA, laneB],
      selected: { kind: "lane", channelId: "lane-a", snapshotId: null },
    });

    const tiles = wrapper.findAllComponents(ChannelTile);
    expect(tiles).toHaveLength(2);
    expect(tiles[0]!.props("selected")).toBe(true);
    expect(tiles[1]!.props("selected")).toBe(false);

    await tiles[1]!.find("button").trigger("click");
    expect(wrapper.emitted("select")).toEqual([
      [{ kind: "lane", channelId: "lane-b", snapshotId: null }],
    ]);
  });

  it("fans out a multi-snapshot channel with ChannelFan (non-manageable) and emits snapshot picks", async () => {
    const current = makeSnapshot(20, "game [retroarch 2].saves.zip");
    const older = makeSnapshot(19, "game [retroarch 1].saves.zip");
    const lane = channelFixture({
      id: "lane-hist",
      label: "default",
      current_snapshot_id: 20,
      snapshot_count: 2,
      current,
    });
    mocks.getChannelHistory.mockResolvedValue({ data: [current, older] });

    const wrapper = mountPicker({ lanes: [lane] });
    expect(mocks.getChannelHistory).not.toHaveBeenCalled();

    await wrapper.findComponent(ChannelTile).find("button").trigger("click");
    await flushPromises();

    expect(mocks.getChannelHistory).toHaveBeenCalledOnce();
    expect(mocks.getChannelHistory).toHaveBeenCalledWith({
      channelId: "lane-hist",
      limit: 20,
      cursor: undefined,
    });

    const fan = wrapper.findComponent(ChannelFan);
    expect(fan.exists()).toBe(true);
    expect(fan.props("manageable")).toBe(false);

    const cards = fan.findAllComponents(SnapshotCard);
    expect(cards).toHaveLength(2);
    await cards[1]!.find("button").trigger("click");
    expect(wrapper.emitted("select")?.at(-1)).toEqual([
      { kind: "lane", channelId: "lane-hist", snapshotId: 19 },
    ]);

    // Collapsing and re-expanding reuses the cached history.
    fan.vm.$emit("collapse");
    await flushPromises();
    await wrapper.findComponent(ChannelTile).find("button").trigger("click");
    await flushPromises();
    expect(mocks.getChannelHistory).toHaveBeenCalledOnce();
  });

  it("switches to Timeline view, loads channel histories, and selects snapshots from ChannelTimeline", async () => {
    const current = makeSnapshot(20, "game [retroarch 2].saves.zip");
    const older = makeSnapshot(19, "game [retroarch 1].saves.zip");
    const lane = channelFixture({
      id: "lane-tl",
      label: "default",
      current_snapshot_id: 20,
      snapshot_count: 2,
      current,
    });
    mocks.getChannelHistory.mockResolvedValue({ data: [current, older] });

    const wrapper = mountPicker({
      lanes: [lane],
      selected: { kind: "lane", channelId: "lane-tl", snapshotId: null },
    });

    const toggle = wrapper.findComponent(RSegmentedControl);
    toggle.vm.$emit("update:modelValue", "timeline");
    await flushPromises();

    expect(mocks.getChannelHistory).toHaveBeenCalledOnce();
    const timeline = wrapper.findComponent(ChannelTimeline);
    expect(timeline.exists()).toBe(true);
    expect(timeline.props("selectedSnapshotId")).toBe(20);

    timeline.vm.$emit("openSnapshot", lane, older);
    expect(wrapper.emitted("select")).toEqual([
      [{ kind: "lane", channelId: "lane-tl", snapshotId: 19 }],
    ]);
  });

  it("disables non-restorable snapshots with the reason unless imports are allowed", async () => {
    const foreignLane = channelFixture({
      id: "lane-foreign",
      label: "ps2-run",
      snapshot_count: 1,
      current: makeSnapshot(
        30,
        "game [pcsx2].saves.zip",
        {},
        { emulator: "pcsx2" },
      ),
    });
    const rawLane = channelFixture({
      id: "lane-raw",
      label: "device-sync",
      snapshot_count: 1,
      current: makeSnapshot(31, "game.srm", {}, { emulator: "retroarch" }),
    });
    const emptySaveLane = channelFixture({
      id: "lane-nosave",
      label: "states-only",
      snapshot_count: 1,
      current: snapshotFixture({ id: 32, save: null }),
    });

    const blocked = mountPicker({
      lanes: [foreignLane, rawLane, emptySaveLane],
      emulator: "retroarch",
      importsSaves: false,
    });

    const tiles = blocked.findAllComponents(ChannelTile);
    expect(tiles[0]!.props("disabled")).toBe(true);
    expect(tiles[0]!.props("disabledReason")).toBe(
      "play.snapshot-different-emulator:PCSX2",
    );
    expect(tiles[1]!.props("disabled")).toBe(true);
    expect(tiles[1]!.props("disabledReason")).toBe("play.snapshot-not-archive");
    expect(tiles[2]!.props("disabled")).toBe(true);
    expect(tiles[2]!.props("disabledReason")).toBe("play.snapshot-no-save");

    await tiles[0]!.find("button").trigger("click");
    expect(blocked.emitted("select")).toBeUndefined();

    // When the broker imports saves, foreign and raw snapshots become pickable,
    // while a snapshot with no save stays disabled.
    const importable = mountPicker({
      lanes: [foreignLane, rawLane, emptySaveLane],
      emulator: "retroarch",
      importsSaves: true,
    });
    const importTiles = importable.findAllComponents(ChannelTile);
    expect(importTiles[0]!.props("disabled")).toBe(false);
    expect(importTiles[1]!.props("disabled")).toBe(false);
    expect(importTiles[2]!.props("disabled")).toBe(true);
  });

  it("renders legacy saves below lanes and emits a save pick on select", async () => {
    const lane = channelFixture({
      id: "lane-1",
      label: "default",
      snapshot_count: 1,
      current: makeSnapshot(40, "game [retroarch].saves.zip"),
    });
    const legacy = saveFixture({
      id: 77,
      file_name: "legacy [retroarch].saves.zip",
      channel_id: null,
    });

    const wrapper = mountPicker({
      lanes: [lane],
      legacySaves: [legacy],
      selected: { kind: "save", saveId: 77 },
    });

    expect(wrapper.find(".r-stream-save-picker__legacy-head").text()).toContain(
      "play.legacy-saves",
    );
    const list = wrapper.findComponent(AssetList);
    expect(list.exists()).toBe(true);
    expect(list.props("selectedId")).toBe(77);

    await list.vm.$emit("select", legacy);
    expect(wrapper.emitted("select")).toEqual([[{ kind: "save", saveId: 77 }]]);
  });

  it("falls back to snapshot-unavailable when a foreign archive has no emulator", () => {
    const nullEmuLane = channelFixture({
      id: "lane-null-emu",
      label: "unknown",
      snapshot_count: 1,
      current: makeSnapshot(
        50,
        "game.saves.zip",
        {},
        { emulator: null as unknown as string },
      ),
    });
    const emptyEmuLane = channelFixture({
      id: "lane-empty-emu",
      label: "blank",
      snapshot_count: 1,
      current: makeSnapshot(51, "game.saves.zip", {}, { emulator: "" }),
    });

    const wrapper = mountPicker({
      lanes: [nullEmuLane, emptyEmuLane],
      emulator: "retroarch",
      importsSaves: false,
    });

    const tiles = wrapper.findAllComponents(ChannelTile);
    expect(tiles[0]!.props("disabled")).toBe(true);
    expect(tiles[0]!.props("disabledReason")).toBe("play.snapshot-unavailable");
    expect(tiles[1]!.props("disabled")).toBe(true);
    expect(tiles[1]!.props("disabledReason")).toBe("play.snapshot-unavailable");
  });

  it("invalidates cached history when a lane's head or snapshot count changes", async () => {
    const snap20 = makeSnapshot(20, "game [retroarch 2].saves.zip");
    const snap19 = makeSnapshot(19, "game [retroarch 1].saves.zip");
    const snap21 = makeSnapshot(21, "game [retroarch 3].saves.zip");
    const laneV1 = channelFixture({
      id: "lane-hist",
      label: "default",
      current_snapshot_id: 20,
      snapshot_count: 2,
      current: snap20,
    });
    const laneV2 = channelFixture({
      id: "lane-hist",
      label: "default",
      current_snapshot_id: 21,
      snapshot_count: 3,
      current: snap21,
    });
    mocks.getChannelHistory
      .mockResolvedValueOnce({ data: [snap20, snap19] })
      .mockResolvedValueOnce({ data: [snap21, snap20, snap19] });

    const wrapper = mountPicker({ lanes: [laneV1] });
    await wrapper.findComponent(ChannelTile).find("button").trigger("click");
    await flushPromises();

    expect(mocks.getChannelHistory).toHaveBeenCalledTimes(1);
    expect(wrapper.findAllComponents(SnapshotCard)).toHaveLength(2);

    // Updating the lane while expanded refetches fresh history.
    await wrapper.setProps({ lanes: [laneV2] });
    await flushPromises();

    expect(mocks.getChannelHistory).toHaveBeenCalledTimes(2);
    expect(wrapper.findAllComponents(SnapshotCard)).toHaveLength(3);
  });

  it("formats history fetch errors with server detail via errorMessage", async () => {
    const lane = channelFixture({
      id: "lane-err",
      label: "default",
      snapshot_count: 2,
      current: makeSnapshot(60, "game [retroarch].saves.zip"),
    });
    const axiosErr = new AxiosError(
      "Request failed with status code 500",
      "ERR_BAD_RESPONSE",
      undefined,
      undefined,
      {
        status: 500,
        statusText: "Internal Server Error",
        headers: {},
        config: {} as InternalAxiosRequestConfig,
        data: { detail: "Snapshot storage offline" },
      },
    );
    mocks.getChannelHistory.mockRejectedValueOnce(axiosErr);

    const wrapper = mountPicker({ lanes: [lane] });
    await wrapper.findComponent(ChannelTile).find("button").trigger("click");
    await flushPromises();

    expect(wrapper.find(".r-stream-save-picker__history-error").text()).toBe(
      "channels.cant-load:Snapshot storage offline",
    );
  });

  it("preserves an already-selected older snapshot when expanding its tile", async () => {
    const current = makeSnapshot(20, "game [retroarch 20].saves.zip");
    const older = makeSnapshot(19, "game [retroarch 19].saves.zip");
    const lane = channelFixture({
      id: "lane-a",
      label: "default",
      snapshot_count: 2,
      current_snapshot_id: 20,
      current,
    });
    mocks.getChannelHistory.mockResolvedValueOnce({ data: [current, older] });

    const wrapper = mountPicker({
      lanes: [lane],
      selected: { kind: "lane", channelId: "lane-a", snapshotId: 19 },
    });

    await wrapper.findComponent(ChannelTile).find("button").trigger("click");
    await flushPromises();

    expect(wrapper.emitted("select")).toBeUndefined();
    expect(wrapper.findComponent(ChannelFan).props("selectedSnapshotId")).toBe(
      19,
    );
  });
});
