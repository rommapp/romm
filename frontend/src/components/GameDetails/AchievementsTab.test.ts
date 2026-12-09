import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { RSegmentedControl } from "@/lib";
import type { AchievementRow } from "@/utils/achievements";
import AchievementsTab, { type AchievementSource } from "./AchievementsTab.vue";

vi.mock("vue-i18n");

function row(overrides: Partial<AchievementRow>): AchievementRow {
  return {
    key: "row",
    title: "Title",
    description: "Description",
    icon: "",
    earned: false,
    unlockedAt: null,
    hidden: false,
    points: null,
    type: null,
    globalPercent: null,
    ...overrides,
  };
}

const ra: AchievementSource = {
  id: "retroachievements",
  name: "RetroAchievements",
  rows: [row({ key: "ra:1", title: "Ring Collector", points: 10 })],
};

const steam: AchievementSource = {
  id: "steam",
  name: "Steam",
  rows: [
    row({
      key: "steam:WIN",
      title: "Winner",
      earned: true,
      unlockedAt: 1700000000,
      globalPercent: 42,
    }),
    row({ key: "steam:SECRET", title: "Spoiler", hidden: true }),
  ],
};

const titles = (wrapper: ReturnType<typeof mount>) =>
  wrapper.findAll(".r-det-ach__title").map((t) => t.text());

describe("AchievementsTab", () => {
  it("shows no source switch for a single provider", () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [ra] } });

    expect(wrapper.findComponent(RSegmentedControl).exists()).toBe(false);
    expect(titles(wrapper)).toEqual(["Ring Collector"]);
  });

  it("switches between providers", async () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [ra, steam] } });
    expect(titles(wrapper)).toEqual(["Ring Collector"]);

    await wrapper
      .findComponent(RSegmentedControl)
      .vm.$emit("update:modelValue", "steam");

    expect(titles(wrapper)).toEqual(["Winner", "rom.achievements-hidden"]);
    expect(wrapper.text()).toContain("rom.achievements-completion");
    expect(wrapper.text()).not.toContain("rom.achievements-total-points");
  });

  it("keeps a locked hidden achievement's text secret", () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [steam] } });

    expect(wrapper.text()).not.toContain("Spoiler");
    expect(wrapper.text()).toContain("rom.achievements-hidden-description");
  });

  it("shows when an achievement was unlocked", () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [steam] } });

    expect(wrapper.find(".r-det-ach__meta").text()).toContain(
      "rom.achievements-unlocked-on",
    );
  });

  it("falls back to the first provider when the chosen one goes away", async () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [ra, steam] } });
    await wrapper
      .findComponent(RSegmentedControl)
      .vm.$emit("update:modelValue", "steam");

    await wrapper.setProps({ sources: [ra] });

    expect(titles(wrapper)).toEqual(["Ring Collector"]);
  });
});
