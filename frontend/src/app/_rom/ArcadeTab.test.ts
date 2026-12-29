import { shallowMount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { RomArcadeDBMetadata } from "@/__generated__";
import { RTag } from "@/lib";
import ArcadeTab from "./ArcadeTab.vue";

vi.mock("vue-i18n");

function mount(metadata: RomArcadeDBMetadata) {
  return shallowMount(ArcadeTab, {
    props: { metadata },
    global: {
      stubs: {
        RTag: {
          props: { text: String, tone: String },
          template: "<span>{{ text }}</span>",
        },
        "i18n-t": true,
      },
    },
  });
}

function fact(wrapper: ReturnType<typeof mount>, label: string) {
  const row = wrapper
    .findAll(".arcade-tab__fact")
    .find((r) => r.find("dt").text() === label);
  return row?.find("dd");
}

describe("ArcadeTab", () => {
  it.each([
    [
      "https://adb.arcadeitalia.net/?mame=pacman",
      "https://adb.arcadeitalia.net/?mame=pacman",
    ],
    ["javascript:alert(1)", "https://adb.arcadeitalia.net"],
  ])("credits the source at a web address only (%s)", (stored, href) => {
    const wrapper = shallowMount(ArcadeTab, {
      props: { metadata: { arcadedb_url: stored } },
      global: {
        stubs: { "i18n-t": { template: "<p><slot name='source' /></p>" } },
      },
    });

    expect(wrapper.get("a").attributes("href")).toBe(href);
  });

  it("spells out MAME's screen notation without the rotation", () => {
    const wrapper = mount({
      screen_orientation: "Vertical",
      screen_resolution: "384x224px @59.637405Hz R270",
    });

    expect(fact(wrapper, "rom.arcade-screen")?.text()).toBe(
      "Vertical · 384×224 · 59.64 Hz",
    );
  });

  it("lists every screen of a multi-screen set", () => {
    const wrapper = mount({
      screen_resolution: "288x224px @60Hz R0, 288x224px @60Hz R0",
    });

    expect(fact(wrapper, "rom.arcade-screen")?.text()).toBe(
      "288×224 · 60.00 Hz, 288×224 · 60.00 Hz",
    );
  });

  it("keeps a screen value it can't parse as sent", () => {
    const wrapper = mount({ screen_resolution: "Vector" });

    expect(fact(wrapper, "rom.arcade-screen")?.text()).toBe("Vector");
  });

  it("capitalizes the controls", () => {
    const wrapper = mount({ controls: "joystick (8-way)", buttons: 2 });

    expect(fact(wrapper, "rom.arcade-controls")?.text()).toBe(
      'Joystick (8-way) · rom.arcade-buttons-n:{"n":2}:2',
    );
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

    expect(wrapper.find(".arcade-tab__history-text").text()).toBe(
      "Released in 1992.",
    );
    expect(wrapper.find(".arcade-tab__copyright").text()).toBe(
      "(C) arcade-history.com",
    );
  });

  it("leaves the history out when there is none", () => {
    const wrapper = mount({ controls: "joystick (8-way)" });

    expect(wrapper.find(".arcade-tab__history").exists()).toBe(false);
  });
});
