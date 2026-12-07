import { shallowMount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { RomArcadeDBMetadata } from "@/__generated__";
import { RTag } from "@/lib";
import ArcadeDetails from "./ArcadeDetails.vue";

vi.mock("vue-i18n");

function mount(metadata: RomArcadeDBMetadata) {
  return shallowMount(ArcadeDetails, {
    props: { metadata },
    global: {
      stubs: {
        RTag: {
          props: { text: String, tone: String },
          template: "<span>{{ text }}</span>",
        },
        RCollapsible: { template: "<div><slot /></div>" },
        "i18n-t": true,
      },
    },
  });
}

function fact(wrapper: ReturnType<typeof mount>, label: string) {
  const row = wrapper
    .findAll(".arcade-details__fact")
    .find((r) => r.find("dt").text() === label);
  return row?.find("dd");
}

describe("ArcadeDetails", () => {
  it("spells out nplayers.ini player modes", () => {
    const wrapper = mount({ player_modes: "2P sim / 1P" });

    expect(fact(wrapper, "rom.player-count")?.text()).toBe(
      'rom.arcade-players-sim:{"n":2}:2 / rom.arcade-players-n:{"n":1}:1',
    );
  });

  it("keeps a player mode it can't parse as sent", () => {
    const wrapper = mount({ player_modes: "Non-arcade" });

    expect(fact(wrapper, "rom.player-count")?.text()).toBe("Non-arcade");
  });

  it("tones the emulation status by how well MAME runs the set", () => {
    const wrapper = mount({ emulation_status: "IMPERFECT" });

    const tag = wrapper.findComponent(RTag);
    expect(tag.props("tone")).toBe("warning");
    expect(tag.props("text")).toBe("rom.arcade-emulation-imperfect");
  });

  it("puts the history's copyright line under it", () => {
    const wrapper = mount({
      history: "Released in 1992.",
      history_copyright_short: "(C) arcade-history.com",
    });

    expect(wrapper.find(".arcade-details__history-text").text()).toBe(
      "Released in 1992.",
    );
    expect(wrapper.find(".arcade-details__copyright").text()).toBe(
      "(C) arcade-history.com",
    );
  });

  it("leaves the history out when there is none", () => {
    const wrapper = mount({ controls: "joystick (8-way)" });

    expect(wrapper.find(".arcade-details__history").exists()).toBe(false);
  });
});
