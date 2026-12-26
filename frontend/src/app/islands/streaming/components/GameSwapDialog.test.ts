import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { SwapCandidate } from "@/app/islands/streaming/api";
import { swapCandidateFixture } from "@/app/islands/streaming/swapCandidate.fixtures";
import storeAuth from "@/app/stores/auth";
import storeCollections from "@/app/stores/collections";
import { collectionFixture } from "@/app/utils/collection.fixtures";
import { userFixture } from "@/app/utils/user.fixtures";
import GameSwapDialog from "./GameSwapDialog.vue";

const state = vi.hoisted(() => ({
  candidates: [] as SwapCandidate[],
  initialId: 7 as number | null,
  collectionId: null as { value: number | null } | null,
  refused: false,
  refusedRef: null as { value: boolean } | null,
}));

vi.mock("vue-i18n");
vi.mock(
  "@/app/islands/streaming/composables/useGameSwapCandidates",
  async () => {
    const { ref, computed } = await import("vue");
    return {
      useGameSwapCandidates: () => {
        return {
          collectionId: (state.collectionId = ref(state.initialId)),
          candidates: computed(() => state.candidates),
          swappable: computed(() =>
            state.candidates.filter((c) => c.swappable),
          ),
          loading: ref(false),
          failed: ref(false),
          unsupported: ref(false),
          refused: (state.refusedRef = ref(state.refused)),
        };
      },
    };
  },
);

const RDialog = {
  props: { modelValue: { type: Boolean, default: false } },
  template: `<div><slot name="content" /><slot name="footer" /></div>`,
};
const RSelect = {
  props: {
    modelValue: { type: [Number, null], default: null },
    items: { type: Array, default: () => [] },
    disabled: { type: Boolean, default: false },
    label: { type: String, default: "" },
  },
  emits: ["update:modelValue"],
  template: `<div :class="label === 'play.swap-game' ? 'games' : 'colls'"><button v-for="i in items" :key="i.value" class="item" :disabled="i.disabled" @click="$emit('update:modelValue', i.value)">{{ i.title }}</button></div>`,
};
const RButton = {
  props: {
    disabled: { type: Boolean, default: false },
    loading: { type: Boolean, default: false },
  },
  template: `<button :disabled="disabled"><slot /></button>`,
};

const cand = swapCandidateFixture;

function mountDialog(currentRom: number | null = 1) {
  return mount(GameSwapDialog, {
    props: {
      modelValue: true,
      platform: "snes",
      container: "c1",
      claimedAt: "t1",
      currentRom,
    },
    global: { stubs: { RDialog, RSelect, RButton } },
  });
}

describe("GameSwapDialog", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    storeAuth().setCurrentUser(userFixture({ id: 1 }));
    storeCollections().allCollections = [
      collectionFixture({ id: 7, user_id: 1 }),
      collectionFixture({ id: 8, user_id: 2, is_public: true }),
      collectionFixture({ id: 9, user_id: 2, is_public: false }),
    ];
    state.candidates = [];
    state.initialId = 7;
    state.refused = false;
  });

  it("disables Random with a single candidate", async () => {
    state.candidates = [
      cand(1, { swappable: false, reason: "current_game" }),
      cand(2),
    ];
    const wrapper = mountDialog();
    await flushPromises();
    expect(wrapper.get(".r-swap__random").attributes("disabled")).toBeDefined();
  });

  it("enables Random with two or more candidates and only picks", async () => {
    state.candidates = [cand(2), cand(3)];
    const wrapper = mountDialog();
    await flushPromises();
    const random = wrapper.get(".r-swap__random");
    expect(random.attributes("disabled")).toBeUndefined();
    await random.trigger("click");
    expect(wrapper.emitted("swap")).toBeUndefined();
    await wrapper.get(".r-swap__confirm").trigger("click");
    expect(wrapper.emitted("swap")).toHaveLength(1);
  });

  it("leaves out the current game and disables refused ones with the reason", async () => {
    state.candidates = [
      cand(1, { swappable: false, reason: "current_game" }),
      cand(2, { swappable: false, reason: "not_on_this_station" }),
      cand(3),
    ];
    const wrapper = mountDialog();
    await flushPromises();
    const items = wrapper.findAll(".games .item");
    expect(items).toHaveLength(2);
    expect(items[0]!.text()).toContain("play.swap-reason-station");
    expect(items[0]!.attributes("disabled")).toBeDefined();
    expect(items[1]!.attributes("disabled")).toBeUndefined();
  });

  it("names a game hidden from a player in the room", async () => {
    state.candidates = [
      cand(2, { swappable: false, reason: "hidden_from_guests" }),
      cand(3),
    ];
    const wrapper = mountDialog();
    await flushPromises();
    const items = wrapper.findAll(".games .item");
    expect(items[0]!.text()).toContain("play.swap-reason-guests");
    expect(items[0]!.attributes("disabled")).toBeDefined();
  });

  it("is off with a reason when the emulator cannot swap", async () => {
    state.candidates = [
      cand(2, { swappable: false, reason: "emulator_cannot_swap" }),
    ];
    const wrapper = mountDialog();
    await flushPromises();
    expect(wrapper.text()).toContain("play.swap-reason-emulator");
    expect(wrapper.get(".r-swap__random").attributes("disabled")).toBeDefined();
    expect(
      wrapper.get(".r-swap__confirm").attributes("disabled"),
    ).toBeDefined();
  });

  it("emits the chosen game once confirmed", async () => {
    state.candidates = [cand(2), cand(3)];
    const wrapper = mountDialog();
    await flushPromises();
    await wrapper.findAll(".games .item")[1]!.trigger("click");
    await wrapper.get(".r-swap__confirm").trigger("click");
    expect(wrapper.emitted("swap")![0]).toEqual([3, "snes", "Game 3"]);
  });

  it("lists only collections the host owns or that are public", async () => {
    const wrapper = mountDialog();
    await flushPromises();
    expect(wrapper.findAll(".colls .item")).toHaveLength(2);
  });

  it("forgets a remembered collection that is no longer offered", async () => {
    // 9 is someone else's private collection, so it is not in the list.
    state.initialId = 9;
    mountDialog();
    await flushPromises();
    expect(state.collectionId!.value).toBeNull();
  });

  it("keeps a remembered collection that is still offered", async () => {
    state.initialId = 8;
    mountDialog();
    await flushPromises();
    expect(state.collectionId!.value).toBe(8);
  });

  it("keeps the remembered collection while another fetch of the list runs", async () => {
    // While a fetch runs, fetchCollections returns [] at once; the dialog must
    // wait for the real list before checking the remembered ID.
    const collections = storeCollections();
    const list = collections.allCollections;
    collections.allCollections = [];
    collections.fetchingCollections = true;
    const fetch = vi.spyOn(collections, "fetchCollections");
    mountDialog();
    await flushPromises();
    expect(fetch).not.toHaveBeenCalled();
    expect(state.collectionId!.value).toBe(7);
    collections.allCollections = list;
    collections.fetchingCollections = false;
    await flushPromises();
    expect(state.collectionId!.value).toBe(7);
  });

  it("keeps the remembered collection when the other fetch of the list fails", async () => {
    const collections = storeCollections();
    collections.allCollections = [];
    collections.fetchingCollections = true;
    const fetch = vi
      .spyOn(collections, "fetchCollections")
      .mockRejectedValue(new Error("down"));
    mountDialog();
    await flushPromises();
    // The other fetch fails and leaves no list; this one fails too.
    collections.fetchingCollections = false;
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(state.collectionId!.value).toBe(7);
  });

  it("reads the list again on open when the first load failed", async () => {
    const collections = storeCollections();
    collections.allCollections = [];
    const fetch = vi
      .spyOn(collections, "fetchCollections")
      .mockRejectedValueOnce(new Error("down"))
      .mockImplementationOnce(() => {
        collections.allCollections = [collectionFixture({ id: 7, user_id: 1 })];
        return Promise.resolve(collections.allCollections);
      });
    const wrapper = mountDialog();
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(1);
    await wrapper.setProps({ modelValue: false });
    await wrapper.setProps({ modelValue: true });
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(wrapper.findAll(".colls .item")).toHaveLength(1);
  });

  it("reads the list again on a refusal and forgets a collection gone elsewhere", async () => {
    const collections = storeCollections();
    mountDialog();
    await flushPromises();
    expect(state.collectionId!.value).toBe(7);
    // Collection 7 was deleted in another tab, so the server list lacks it.
    const fetch = vi
      .spyOn(collections, "fetchCollections")
      .mockImplementation(() => {
        collections.allCollections = [
          collectionFixture({ id: 8, user_id: 2, is_public: true }),
        ];
        return Promise.resolve(collections.allCollections);
      });
    state.refusedRef!.value = true;
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(state.collectionId!.value).toBeNull();
  });

  it("keeps a refused collection the fresh list still offers", async () => {
    const collections = storeCollections();
    mountDialog();
    await flushPromises();
    const fetch = vi
      .spyOn(collections, "fetchCollections")
      .mockResolvedValue(collections.allCollections);
    state.refusedRef!.value = true;
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(state.collectionId!.value).toBe(7);
  });

  it("words a refusal of an offered collection as the session, not the collection", async () => {
    state.refused = true;
    const wrapper = mountDialog();
    await flushPromises();
    expect(wrapper.text()).toContain("play.swap-candidates-unavailable");
    expect(wrapper.text()).not.toContain("play.swap-candidates-refused");
  });

  it("does not offer the game a swap moved to while its rows are stale", async () => {
    // A list read before the swap: game 3 was a candidate then, but it runs now.
    state.candidates = [cand(2), cand(3)];
    const wrapper = mountDialog(3);
    await flushPromises();
    expect(wrapper.findAll(".games .item").map((b) => b.text())).toEqual([
      "Game 2",
    ]);
    expect(wrapper.get(".r-swap__random").attributes("disabled")).toBeDefined();
  });

  it("starts each opening with no game picked", async () => {
    state.candidates = [cand(2), cand(3)];
    const wrapper = mountDialog();
    await flushPromises();
    await wrapper.findAll(".games .item")[1]!.trigger("click");
    await wrapper.setProps({ modelValue: false });
    await wrapper.setProps({ modelValue: true });
    expect(
      wrapper.get(".r-swap__confirm").attributes("disabled"),
    ).toBeDefined();
  });

  it("reads the list itself on a refusal even after another fetch ran", async () => {
    const collections = storeCollections();
    mountDialog();
    await flushPromises();
    // Another fetch is running; the old list stays in the store meanwhile.
    collections.fetchingCollections = true;
    const fetch = vi
      .spyOn(collections, "fetchCollections")
      .mockImplementation(() => {
        collections.allCollections = [
          collectionFixture({ id: 8, user_id: 2, is_public: true }),
        ];
        return Promise.resolve(collections.allCollections);
      });
    state.refusedRef!.value = true;
    await flushPromises();
    collections.fetchingCollections = false;
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(state.collectionId!.value).toBeNull();
  });
});
