import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import { romFixture } from "@/app/utils/rom.fixtures";
import GameActionButton from "./GameActionButton.vue";

const play = vi.fn();
const openInSteam = vi.fn();
const openInFlashpoint = vi.fn();
const needsLaunchConfirm = { value: false };

vi.mock("vue-i18n");

vi.mock("@/lib/composables/useBreakpoint", () => ({
  useBreakpoint: () => ({ smAndDown: ref(false) }),
}));

vi.mock("@/app/game-actions/useGameActions", () => ({
  GAME_ACTIONS_KEY: Symbol("game-actions"),
  useGameActions: () => ({
    play,
    openInSteam,
    openInFlashpoint,
    needsLaunchConfirm,
    playPath: (player: string) =>
      player === "stream" ? "/rom/1/stream" : "/rom/1/ejs",
    streamActionLabel: { value: "rom.stream" },
    isFavorited: { value: false },
    currentStatusKey: { value: null },
  }),
}));

type Props = InstanceType<typeof GameActionButton>["$props"];

function mountBtn(props: Partial<Props> = {}) {
  return mount(GameActionButton, {
    props: { rom: romFixture({ id: 1 }), action: "play", ...props },
    global: { stubs: { RIcon: true, RTooltip: true } },
  });
}

// Dispatches a real click and reports whether the component prevented it,
// then prevents it anyway so jsdom never tries to follow the href.
function click(el: Element, init: MouseEventInit = {}): boolean {
  let prevented = false;
  el.addEventListener(
    "click",
    (e) => {
      prevented = e.defaultPrevented;
      e.preventDefault();
    },
    { once: true },
  );
  el.dispatchEvent(
    new MouseEvent("click", { bubbles: true, cancelable: true, ...init }),
  );
  return prevented;
}

beforeEach(() => {
  needsLaunchConfirm.value = false;
});

describe("GameActionButton: launch links", () => {
  it("stays a button unless asked to link", () => {
    const wrapper = mountBtn();

    expect(wrapper.find("button.r-game-btn").exists()).toBe(true);
    expect(wrapper.find("a").exists()).toBe(false);
  });

  it("links play and stream to their player documents", () => {
    const playLink = mountBtn({ link: true }).get("a.r-game-btn");
    const streamLink = mountBtn({ link: true, action: "stream" }).get(
      "a.r-game-btn",
    );

    expect(playLink.attributes("href")).toBe("/rom/1/ejs");
    expect(playLink.attributes("type")).toBeUndefined();
    expect(streamLink.attributes("href")).toBe("/rom/1/stream");
  });

  it("launches in place on a plain click", () => {
    const wrapper = mountBtn({ link: true });

    expect(click(wrapper.get("a").element)).toBe(true);
    expect(play).toHaveBeenCalledWith("local");
  });

  it("leaves a modified click to the browser so the player opens elsewhere", () => {
    const wrapper = mountBtn({ link: true, action: "stream" });

    expect(click(wrapper.get("a").element, { ctrlKey: true })).toBe(false);
    expect(play).not.toHaveBeenCalled();
  });

  it("leaves a non-primary click to the browser too", () => {
    const wrapper = mountBtn({ link: true });

    expect(click(wrapper.get("a").element, { button: 1 })).toBe(false);
    expect(play).not.toHaveBeenCalled();
  });

  it("keeps a shelved game's launch as a button so it always confirms", () => {
    needsLaunchConfirm.value = true;
    const wrapper = mountBtn({ link: true });

    expect(wrapper.find("a").exists()).toBe(false);
    click(wrapper.get("button.r-game-btn").element, { ctrlKey: true });
    expect(play).toHaveBeenCalledWith("local");
  });

  it.each([
    ["steam", "rom.open-in-steam", "steam.png", openInSteam],
    [
      "flashpoint",
      "rom.open-in-flashpoint",
      "flashpoint.png",
      openInFlashpoint,
    ],
  ] as const)(
    "opens %s through the composable from a labelled logo button",
    (action, label, logo, open) => {
      const wrapper = mountBtn({ link: true, action });
      const btn = wrapper.get("button.r-game-btn");

      expect(btn.attributes("aria-label")).toBe(label);
      expect(btn.get("img").attributes("src")).toContain(logo);
      click(btn.element);
      expect(open).toHaveBeenCalledTimes(1);
    },
  );

  it("keeps the other actions as buttons even when asked to link", () => {
    const wrapper = mountBtn({ link: true, action: "download" });

    expect(wrapper.find("button.r-game-btn").exists()).toBe(true);
    expect(wrapper.find("a").exists()).toBe(false);
  });
});
