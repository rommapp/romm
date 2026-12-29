/* eslint-disable vue/one-component-per-file */
import { flushPromises, mount, RouterLinkStub } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import type { RAUserGameProgression } from "@/__generated__";
import storeAuth from "@/app/stores/auth";
import { romFixture } from "@/app/utils/rom.fixtures";
import { userFixture } from "@/app/utils/user.fixtures";
import RecentAchievementsWidget from "./RecentAchievementsWidget.vue";

const { getRomsByRaIds } = vi.hoisted(() => ({ getRomsByRaIds: vi.fn() }));

vi.mock("vue-i18n");

vi.mock("@/app/plugins/router", () => ({
  ROUTES: { ROM: "rom" },
}));

vi.mock("@/app/services/api/rom", () => ({
  default: { getRomsByRaIds },
}));

vi.mock("@/app/composables/useSocketEvent", () => ({
  useSocketEvent: vi.fn(),
}));

vi.mock("@/lib", () => ({
  RButton: defineComponent({
    props: {
      disabled: { type: Boolean, default: false },
      ariaLabel: { type: String, default: "" },
    },
    emits: ["click"],
    template:
      '<button :aria-label="ariaLabel" :disabled="disabled" @click="$emit(\'click\')" />',
  }),
  RImage: defineComponent({
    props: { src: { type: String, default: "" } },
    template: '<img :src="src" />',
  }),
}));

vi.mock("./WidgetCard.vue", () => ({
  default: defineComponent({
    props: { loading: { type: Boolean, default: false } },
    template:
      "<section :data-loading='loading'><slot name='action' /><slot v-if='!loading' /></section>",
  }),
}));

function game(
  raId: number,
  unlocks: { ra_id: number; title: string; date: string }[],
): RAUserGameProgression {
  return {
    rom_ra_id: raId,
    max_possible: 10,
    num_awarded: unlocks.length,
    num_awarded_hardcore: 0,
    icon_url: `https://media.example/icon-${raId}.png`,
    earned_achievements: unlocks.map((u) => ({
      id: String(u.ra_id),
      badge_url: `https://media.example/badge-${u.ra_id}.png`,
      ...u,
    })),
  };
}

function signIn(results: RAUserGameProgression[]) {
  storeAuth().setCurrentUser(
    userFixture({ ra_progression: { total: results.length, results } }),
  );
}

function mountWidget() {
  return mount(RecentAchievementsWidget, {
    global: { stubs: { RouterLink: RouterLinkStub } },
  });
}

const arrow = (wrapper: ReturnType<typeof mountWidget>, key: string) =>
  wrapper.get(`button[aria-label="home.widget-recent-achievements-${key}"]`);

describe("RecentAchievementsWidget", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    getRomsByRaIds.mockReset();
  });

  it("pages through the newest unlocks of library games", async () => {
    signIn([
      game(10, [
        { ra_id: 1, title: "Old", date: "2026-01-01 10:00:00" },
        { ra_id: 2, title: "New", date: "2026-03-01 10:00:00" },
      ]),
      game(20, [{ ra_id: 3, title: "Elsewhere", date: "2026-02-01 10:00:00" }]),
    ]);
    getRomsByRaIds.mockResolvedValue({
      data: { items: [romFixture({ id: 7, name: "Sonic", ra_id: 10 })] },
    });

    const wrapper = mountWidget();
    await flushPromises();

    expect(getRomsByRaIds).toHaveBeenCalledExactlyOnceWith([10, 20]);
    expect(wrapper.text()).toContain("New");
    expect(wrapper.text()).toContain("Sonic");
    expect(wrapper.text()).toContain("1 / 2");
    expect(wrapper.get("img").attributes("src")).toBe(
      "https://media.example/badge-2.png",
    );
    expect(wrapper.getComponent(RouterLinkStub).props("to")).toEqual({
      name: "rom",
      params: { rom: 7 },
      query: { tab: "achievements" },
    });
    expect(arrow(wrapper, "prev").attributes("disabled")).toBeDefined();

    await arrow(wrapper, "next").trigger("click");

    expect(wrapper.text()).toContain("Old");
    expect(wrapper.text()).toContain("2 / 2");
    expect(arrow(wrapper, "next").attributes("disabled")).toBeDefined();
  });

  it("stays hidden without unlocks and asks for nothing", async () => {
    signIn([]);

    const wrapper = mountWidget();
    await flushPromises();

    expect(getRomsByRaIds).not.toHaveBeenCalled();
    expect(wrapper.find("section").exists()).toBe(false);
  });

  it("stays hidden when the lookup fails", async () => {
    signIn([game(10, [{ ra_id: 1, title: "First", date: "2026-01-01" }])]);
    getRomsByRaIds.mockRejectedValue(new Error("offline"));

    const wrapper = mountWidget();
    await flushPromises();

    expect(wrapper.find("section").exists()).toBe(false);
  });
});
