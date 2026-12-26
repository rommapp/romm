import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";
import { defineComponent, h, nextTick, ref } from "vue";
import { useNavGlass } from "@/app/composables/useNavGlass";
import { stubResizeObserver } from "@/lib/test-utils/resizeObserver";
import { usePinnedToolbar } from "./usePinnedToolbar";

const NAV_H = 58;
const NATURAL_TOP = 300;

function setup({ page = false } = {}) {
  const scrollTop = ref(0);
  let api!: ReturnType<typeof usePinnedToolbar>;
  const wrapper = mount(
    defineComponent({
      setup() {
        api = usePinnedToolbar(page ? undefined : scrollTop);
        return () => h("div");
      },
    }),
  );
  return { scrollTop, api, wrapper };
}

// happy-dom has no layout to scroll, so the offset is stubbed.
function setPageScroll(top: number) {
  Object.defineProperty(document.documentElement, "scrollTop", {
    value: top,
    configurable: true,
  });
  window.dispatchEvent(new Event("scroll"));
}

// A header, the sentinel at the toolbar's natural top, and the sticky toolbar.
function bindShell(api: ReturnType<typeof usePinnedToolbar>) {
  const parent = document.createElement("div");
  const header = document.createElement("div");
  const sentinel = document.createElement("div");
  const toolbar = document.createElement("div");
  toolbar.style.top = `${NAV_H}px`;
  Object.defineProperty(sentinel, "offsetTop", { value: NATURAL_TOP });
  Object.defineProperty(sentinel, "offsetParent", { value: null });
  parent.append(header, sentinel, toolbar);
  document.body.append(parent);
  api.bindSentinel(sentinel);
  api.bindToolbar(toolbar);
  return { header, sentinel, toolbar };
}

describe("usePinnedToolbar", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    setPageScroll(0);
  });

  it("pins once the scroller reaches the toolbar's natural top", async () => {
    const { scrollTop, api } = setup();
    const { innerScrolled, innerGlass } = useNavGlass();
    bindShell(api);
    expect(api.pinDistance.value).toBe(NATURAL_TOP - NAV_H);

    scrollTop.value = NATURAL_TOP - NAV_H - 1;
    await nextTick();
    expect(api.pinned.value).toBe(false);
    expect(innerScrolled.value).toBe(true);
    expect(innerGlass.value).toBe(false);

    scrollTop.value = NATURAL_TOP - NAV_H;
    await nextTick();
    expect(api.pinned.value).toBe(true);
    expect(innerGlass.value).toBe(true);
  });

  it("never takes the top bar's glass without a toolbar", async () => {
    const { scrollTop, api } = setup();
    const { innerScrolled, innerGlass } = useNavGlass();

    scrollTop.value = 500;
    await nextTick();
    expect(api.pinned.value).toBe(false);
    expect(innerScrolled.value).toBe(true);
    expect(innerGlass.value).toBe(false);
  });

  it("follows the window when the page scrolls", async () => {
    const { api } = setup({ page: true });
    const { innerScrolled, innerGlass, handoff } = useNavGlass();
    bindShell(api);
    expect(handoff.value).toBe(true);

    setPageScroll(NATURAL_TOP - NAV_H);
    await nextTick();
    expect(api.pinned.value).toBe(true);
    expect(innerGlass.value).toBe(true);
    // The top bar reads the window scroll itself.
    expect(innerScrolled.value).toBe(false);
  });

  it("hands the glass back to the top bar on unmount", async () => {
    const { scrollTop, api, wrapper } = setup();
    const { innerScrolled, innerGlass } = useNavGlass();
    bindShell(api);
    scrollTop.value = 1000;
    await nextTick();
    expect(innerGlass.value).toBe(true);

    wrapper.unmount();
    expect(innerScrolled.value).toBe(false);
    expect(innerGlass.value).toBe(false);
    expect(useNavGlass().handoff.value).toBe(false);
  });

  it("watches the header and re-measures when the toolbar resizes", async () => {
    const ro = stubResizeObserver();
    const { api } = setup();
    const { header, toolbar } = bindShell(api);
    await nextTick();
    expect(ro.isObserved(header)).toBe(true);

    toolbar.getBoundingClientRect = () => new DOMRect(0, 0, 800, 48);
    ro.resize(toolbar, 800, 48);
    expect(api.toolbarHeight.value).toBe(48);
  });

  it("stops observing on unmount", async () => {
    const ro = stubResizeObserver();
    const { api, wrapper } = setup();
    const { toolbar } = bindShell(api);
    await nextTick();
    expect(ro.isObserved(toolbar)).toBe(true);

    wrapper.unmount();

    expect(ro.isObserved(toolbar)).toBe(false);
  });
});
