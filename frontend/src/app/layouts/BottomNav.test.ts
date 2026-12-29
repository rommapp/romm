import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, ref } from "vue";
import {
  dropSupersededSkip,
  isTransitionSkipped,
} from "@/app/plugins/transition";
import {
  stubActiveViewTransition,
  stubStartViewTransition,
} from "@/app/test-utils/viewTransition";
import {
  popEscapable,
  pushEscapable,
} from "@/lib/ui/overlays/RDialog/escapeStack";
import BottomNav from "./BottomNav.vue";

type Target = { fullPath: string };
const hooks: {
  before: ((to: Target) => void) | null;
  after: ((to: Target) => void) | null;
  onError: ((error: unknown, to: Target) => void) | null;
} = { before: null, after: null, onError: null };
const pushed: string[] = [];

vi.mock("vue-i18n");
vi.mock("vue-router", () => ({
  useRoute: () => ({ path: "/collections" }),
  useRouter: () => ({
    push: (to: string) => pushed.push(to),
    beforeEach: (fn: (to: Target) => void) => {
      hooks.before = fn;
      return () => {};
    },
    afterEach: (fn: (to: Target) => void) => {
      hooks.after = fn;
      return () => {};
    },
    onError: (fn: (error: unknown, to: Target) => void) => {
      hooks.onError = fn;
      return () => {};
    },
  }),
}));
vi.mock("@/lib/composables/useBreakpoint", () => ({
  useBreakpoint: () => ({ smAndDown: ref(true) }),
}));

// Records what the router would see when RouterLink navigates on click.
const skippedAtNavigation: boolean[] = [];
const RouterLink = defineComponent({
  props: { to: { type: String, required: true } },
  setup(props) {
    const navigate = () =>
      skippedAtNavigation.push(isTransitionSkipped({ fullPath: props.to }));
    return { navigate };
  },
  template: '<a :href="to" @click="navigate"><slot /></a>',
});

function mountNav() {
  return mount(BottomNav, {
    attachTo: document.body,
    global: { stubs: { RouterLink } },
  });
}

// Taps on <html> where a view transition sends them, at the centre of `el`.
function tapRootOver(el: Element | undefined) {
  vi.spyOn(el!, "getBoundingClientRect").mockReturnValue(
    new DOMRect(100, 700, 80, 52),
  );
  document.documentElement.dispatchEvent(
    new MouseEvent("click", { bubbles: true, clientX: 140, clientY: 726 }),
  );
}

function rootTouch(type: string, clientX = 140) {
  const touch = { identifier: 1, clientX, clientY: 726 };
  const event = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperties(event, {
    touches: {
      value: type === "touchstart" || type === "touchmove" ? [touch] : [],
    },
    changedTouches: { value: [touch] },
  });
  document.documentElement.dispatchEvent(event);
  return event;
}

describe("BottomNav", () => {
  afterEach(() => {
    delete (document as { activeViewTransition?: unknown })
      .activeViewTransition;
    Reflect.deleteProperty(document, "startViewTransition");
  });

  it("uses the filled glyph on every tab", () => {
    const wrapper = mountNav();
    const icons = wrapper.findAll(".r-icon").map((i) => i.classes());

    expect(icons.flat().filter((c) => c.endsWith("-outline"))).toEqual([]);
    expect(icons[0]).toContain("mdi-home");
    expect(icons[2]).toContain("mdi-bookmark");
  });

  it("highlights a tapped tab before the route changes", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");
    expect(tabs[2]?.classes()).toContain("r-segmented-control__btn--active");

    await tabs[1]?.trigger("click");

    expect(tabs[1]?.classes()).toContain("r-segmented-control__btn--active");
    expect(tabs[2]?.classes()).not.toContain(
      "r-segmented-control__btn--active",
    );
  });

  it("marks only the active tab as the current page", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    expect(tabs.map((t) => t.attributes("aria-current"))).toEqual([
      undefined,
      undefined,
      "page",
      undefined,
    ]);

    await tabs[1]?.trigger("click");

    expect(tabs[1]?.attributes("aria-current")).toBe("page");
    expect(tabs[2]?.attributes("aria-current")).toBeUndefined();
  });

  it("hands the highlight back to the route once navigation settles", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    await tabs[1]?.trigger("click");
    hooks.before?.({ fullPath: "/platforms" });
    hooks.after?.({ fullPath: "/platforms" });
    await wrapper.vm.$nextTick();

    expect(tabs[2]?.classes()).toContain("r-segmented-control__btn--active");
  });

  it("skips the view transition before RouterLink navigates", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");
    dropSupersededSkip({ fullPath: "/elsewhere" });
    skippedAtNavigation.length = 0;

    await tabs[1]?.trigger("click");

    expect(skippedAtNavigation).toEqual([true]);
    dropSupersededSkip({ fullPath: "/elsewhere" });
  });

  it("ignores modified clicks that open in a new tab", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    await tabs[1]?.trigger("click", { ctrlKey: true });
    await tabs[3]?.trigger("click", { metaKey: true });

    expect(tabs[2]?.classes()).toContain("r-segmented-control__btn--active");
    expect(tabs[1]?.attributes("aria-current")).toBeUndefined();
  });

  it("follows a tap on the active tab made while another navigation is pending", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    await tabs[1]?.trigger("click");
    await tabs[2]?.trigger("click");

    expect(tabs[2]?.classes()).toContain("r-segmented-control__btn--active");
    expect(tabs[1]?.classes()).not.toContain(
      "r-segmented-control__btn--active",
    );
  });

  it("keeps the latest tap highlighted when an older navigation settles", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    await tabs[1]?.trigger("click");
    hooks.before?.({ fullPath: "/platforms" });
    await tabs[3]?.trigger("click");
    hooks.before?.({ fullPath: "/search" });
    hooks.after?.({ fullPath: "/platforms" });
    await wrapper.vm.$nextTick();

    expect(tabs[3]?.classes()).toContain("r-segmented-control__btn--active");
  });

  it("hands the highlight back when the latest navigation errors", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    await tabs[1]?.trigger("click");
    hooks.before?.({ fullPath: "/platforms" });
    hooks.onError?.(new Error("chunk"), { fullPath: "/platforms" });
    await wrapper.vm.$nextTick();

    expect(tabs[2]?.classes()).toContain("r-segmented-control__btn--active");
  });

  it("ignores errors from a navigation a newer tap superseded", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    await tabs[1]?.trigger("click");
    hooks.before?.({ fullPath: "/platforms" });
    await tabs[3]?.trigger("click");
    hooks.before?.({ fullPath: "/search" });
    hooks.onError?.(new Error("chunk"), { fullPath: "/platforms" });
    await wrapper.vm.$nextTick();

    expect(tabs[3]?.classes()).toContain("r-segmented-control__btn--active");
  });

  it("hands the highlight back when a navigation started outside the bar fails", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");

    await tabs[1]?.trigger("click");
    hooks.before?.({ fullPath: "/platforms" });
    hooks.before?.({ fullPath: "/rom/1" });
    hooks.after?.({ fullPath: "/platforms" });
    hooks.onError?.(new Error("chunk"), { fullPath: "/rom/1" });
    await wrapper.vm.$nextTick();

    expect(tabs[2]?.classes()).toContain("r-segmented-control__btn--active");
  });

  it("follows a tab tap that a running view transition sent to <html>", async () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");
    const skipTransition = stubActiveViewTransition();
    pushed.length = 0;

    tapRootOver(tabs[1]?.element);
    await wrapper.vm.$nextTick();

    expect(skipTransition).toHaveBeenCalledOnce();
    expect(pushed).toEqual(["/platforms"]);
    expect(isTransitionSkipped({ fullPath: "/platforms" })).toBe(true);
    expect(tabs[1]?.classes()).toContain("r-segmented-control__btn--active");
    dropSupersededSkip({ fullPath: "/elsewhere" });
    wrapper.unmount();
  });

  it("follows a touch retargeted to <html> without waiting for a click", async () => {
    const wrapper = mountNav();
    const tab = wrapper.findAll("a")[1]!;
    vi.spyOn(tab.element, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, 700, 80, 52),
    );
    const skipTransition = stubActiveViewTransition();
    pushed.length = 0;

    expect(rootTouch("touchstart").defaultPrevented).toBe(false);
    expect(rootTouch("touchend").defaultPrevented).toBe(true);
    await wrapper.vm.$nextTick();

    expect(skipTransition).toHaveBeenCalledOnce();
    expect(pushed).toEqual(["/platforms"]);
    expect(tab.attributes("aria-current")).toBe("page");
    dropSupersededSkip({ fullPath: "/elsewhere" });
    wrapper.unmount();
  });

  it("recovers retargeted touches when WebKit cannot expose its active transition", async () => {
    await stubStartViewTransition(Promise.resolve());
    const wrapper = mountNav();
    const tab = wrapper.findAll("a")[1]!;
    vi.spyOn(tab.element, "getBoundingClientRect").mockReturnValue(
      new DOMRect(100, 700, 80, 52),
    );
    pushed.length = 0;

    rootTouch("touchstart");
    expect(rootTouch("touchend").defaultPrevented).toBe(true);
    expect(pushed).toEqual(["/platforms"]);
    dropSupersededSkip({ fullPath: "/elsewhere" });
    wrapper.unmount();
  });

  it.each(["swipe", "cancel", "no transition"])(
    "leaves the touch alone after %s",
    (gesture) => {
      const wrapper = mountNav();
      const tab = wrapper.findAll("a")[1]!;
      vi.spyOn(tab.element, "getBoundingClientRect").mockReturnValue(
        new DOMRect(100, 700, 80, 52),
      );
      if (gesture !== "no transition") stubActiveViewTransition();
      pushed.length = 0;

      rootTouch("touchstart");
      if (gesture === "swipe") rootTouch("touchmove", 160);
      if (gesture === "cancel") rootTouch("touchcancel");
      expect(rootTouch("touchend").defaultPrevented).toBe(false);
      expect(pushed).toEqual([]);
      wrapper.unmount();
    },
  );

  it("ignores a tap on <html> outside every tab", () => {
    const wrapper = mountNav();
    const skipTransition = stubActiveViewTransition();
    pushed.length = 0;

    document.documentElement.dispatchEvent(
      new MouseEvent("click", { bubbles: true, clientX: 5, clientY: 5 }),
    );

    expect(skipTransition).not.toHaveBeenCalled();
    expect(pushed).toEqual([]);
    wrapper.unmount();
  });

  it("leaves a tap over a tab to the overlay covering the bar", () => {
    const wrapper = mountNav();
    const tabs = wrapper.findAll(".r-segmented-control__btn");
    const skipTransition = stubActiveViewTransition();
    const panel = document.createElement("div");
    const sheet = { close: vi.fn(), persistent: true, panel: () => panel };
    pushEscapable(sheet);
    pushed.length = 0;

    try {
      tapRootOver(tabs[1]?.element);
    } finally {
      popEscapable(sheet);
    }

    expect(pushed).toEqual([]);
    expect(skipTransition).not.toHaveBeenCalled();
    expect(sheet.close).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
