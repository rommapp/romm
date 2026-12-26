import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { ScanStatsEvent } from "@/app/stores/scanning";
import ScanLiveCounters from "./ScanLiveCounters.vue";

vi.mock("vue-i18n");

const RTooltip = {
  props: { disabled: { type: Boolean, default: false } },
  template: `<span class="tip" :data-disabled="disabled"><slot name="activator" :props="{}" /></span>`,
};

const COUNTS: ScanStatsEvent = {
  total_platforms: 3,
  total_roms: 120,
  scanned_platforms: 2,
  new_platforms: 1,
  identified_platforms: 2,
  scanned_roms: 80,
  new_roms: 5,
  identified_roms: 70,
  scanned_firmware: 4,
  new_firmware: 1,
  updated_roms: 0,
  new_files: 2,
};

function render(stats: Partial<ScanStatsEvent>) {
  return mount(ScanLiveCounters, {
    props: { stats },
    global: { stubs: { RIcon: true, RTooltip } },
  });
}

describe("ScanLiveCounters", () => {
  it("shows scanned out of total for each class", () => {
    const chips = render(COUNTS).findAll(".r-scan-live__chip");

    expect(chips.map((chip) => chip.text().replace(/\s+/g, ""))).toEqual([
      "2/3",
      "80/120",
      "4",
      "2",
    ]);
  });

  it("shows the empty glyph, not a number, when the counts are null", () => {
    const hidden = Object.fromEntries(
      Object.keys(COUNTS).map((key) => [key, null]),
    ) as ScanStatsEvent;
    const wrapper = render(hidden);

    expect(
      wrapper.findAll(".r-scan-live__chip").map((chip) => chip.text().trim()),
    ).toEqual(["—", "—"]);
    expect(wrapper.find(".r-scan-live__chip-den").exists()).toBe(false);
    expect(
      wrapper
        .findAll(".tip")
        .every((tip) => tip.attributes("data-disabled") === "true"),
    ).toBe(true);
  });
});
