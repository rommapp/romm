import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { AchievementRow } from "@/app/games/_rom/details/tabs/achievements/achievements";
import { RSegmentedControl } from "@/lib";
import AchievementsTab, { type AchievementSource } from "./AchievementsTab.vue";

vi.mock("vue-i18n");

function row(overrides: Partial<AchievementRow>): AchievementRow {
  return {
    key: "row",
    title: "Title",
    description: "Description",
    icon: "",
    earned: false,
    hardcore: false,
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

  it("opens the first provider of several", () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [ra, steam] } });

    expect(titles(wrapper)).toEqual(["Ring Collector"]);
  });

  it("shows completion in place of points for a set without points", () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [steam] } });

    expect(wrapper.text()).toContain("rom.achievements-completion");
    expect(wrapper.text()).not.toContain("rom.achievements-total-points");
  });

  it("counts and highlights the achievements earned in hardcore mode", () => {
    const mixed: AchievementSource = {
      ...ra,
      rows: [
        row({ key: "ra:1", earned: true, hardcore: true }),
        row({ key: "ra:2", earned: true }),
      ],
    };
    const wrapper = mount(AchievementsTab, { props: { sources: [mixed] } });

    expect(wrapper.find(".r-det-ach__stat-val--hardcore").text()).toBe("1");
    expect(
      wrapper
        .findAll(".r-det-ach__row")
        .map((r) => r.classes("r-det-ach__row--hardcore")),
    ).toEqual([true, false]);
  });

  it("leaves out the hardcore count when nothing was earned in hardcore mode", () => {
    const wrapper = mount(AchievementsTab, { props: { sources: [steam] } });

    expect(wrapper.text()).not.toContain("rom.achievements-hardcore");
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

  it("clears a type filter when the next game's set has no types", async () => {
    const typed: AchievementSource = {
      ...ra,
      rows: [row({ key: "ra:1", title: "Ring Collector", type: "missable" })],
    };
    const wrapper = mount(AchievementsTab, { props: { sources: [typed] } });
    const missable = wrapper
      .findAll(".r-det-ach__filter")
      .find((b) => b.text().includes("missable"));
    await missable?.trigger("click");

    await wrapper.setProps({ sources: [steam] });

    expect(titles(wrapper)).toEqual(["Winner", "rom.achievements-hidden"]);
  });
});
