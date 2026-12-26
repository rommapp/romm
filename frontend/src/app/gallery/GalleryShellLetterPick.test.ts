import { flushPromises, shallowMount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { h, ref, type SetupContext } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import storeGalleryRoms from "@/app/stores/galleryRoms";
import { stubResizeObserver } from "@/lib/test-utils/resizeObserver";
import GalleryShell from "./GalleryShell.vue";
import AlphaJumpMenu from "./games/jump/AlphaJumpMenu.vue";
import { LIST_HEADER_HEIGHT_PX } from "./games/list/listColumns";

const { getRoms } = vi.hoisted(() => ({ getRoms: vi.fn() }));

vi.mock("vue-i18n");
vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  onBeforeRouteUpdate: vi.fn(),
  onBeforeRouteLeave: vi.fn(),
}));
vi.mock("@/app/services/api/rom", () => ({ default: { getRoms } }));
// The jump menu only renders on phones and tablets.
vi.mock("@/lib/composables/useBreakpoint", () => ({
  useBreakpoint: () => ({
    xs: ref(false),
    smAndDown: ref(true),
    smAndUp: ref(true),
    mdAndUp: ref(false),
    mdAndDown: ref(true),
    lgAndUp: ref(false),
  }),
}));

const ScrollerStub = {
  name: "RVirtualScroller",
  props: {
    startInsetPx: { type: Number, default: 0 },
    endInsetPx: { type: Number, default: 0 },
  },
  emits: ["update:viewportBounds", "update:visibleBounds"],
  setup(_: unknown, { slots, expose }: SetupContext) {
    expose({
      scrollToIndex: vi.fn(),
      scrollTo: vi.fn(),
      containerEl: null,
      scrollStartPx: 0,
      listStartPx: 0,
    });
    return () => h("div", [slots.prepend?.(), slots.sticky?.()]);
  },
};

const ToolbarStub = {
  name: "GalleryToolbar",
  setup(_: unknown, { slots }: SetupContext) {
    return () => h("div", slots.actions?.());
  },
};

// List rows 0-9 are S, 10-19 are T and 20-29 are U.
async function mountShell() {
  getRoms.mockImplementation(() => new Promise(() => {}));
  const galleryRoms = storeGalleryRoms();
  galleryRoms.currentSearch = true;
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: "/search", component: { template: "<div />" } }],
  });
  await router.push("/search?orderBy=name&layout=list");
  const wrapper = shallowMount(GalleryShell, {
    props: { hasHeader: false, searchPlaceholder: "", emptyMessage: "" },
    global: {
      plugins: [router],
      stubs: { RVirtualScroller: ScrollerStub, GalleryToolbar: ToolbarStub },
    },
  });
  await flushPromises();
  galleryRoms.total = 30;
  galleryRoms.charIndex = { S: 0, T: 10, U: 20 };
  galleryRoms.metadataLoaded = true;
  galleryRoms.initialFetching = false;
  await flushPromises();

  const scroller = wrapper.findComponent(ScrollerStub);
  const menu = () => wrapper.findComponent(AlphaJumpMenu);
  return {
    galleryRoms,
    scroller,
    current: () => menu().props("current") as string,
    pick: async (letter: string) => {
      menu().vm.$emit("pick", letter);
      await flushPromises();
    },
    show: async (first: number, last: number, visibleLast = last) => {
      scroller.vm.$emit("update:viewportBounds", { first, last });
      scroller.vm.$emit("update:visibleBounds", { first, last: visibleLast });
      await flushPromises();
    },
    userScroll: async () => {
      await scroller.trigger("wheel");
    },
  };
}

describe("GalleryShell jump menu letter", () => {
  it("marks the picked letter when the screen starts with the letter before", async () => {
    const shell = await mountShell();
    await shell.show(6, 13);
    expect(shell.current()).toBe("S");

    await shell.pick("T");
    await shell.show(6, 13);

    expect(shell.current()).toBe("T");
  });

  it("drops an offscreen pick when the jump ends", async () => {
    const shell = await mountShell();
    await shell.pick("T");
    await shell.show(6, 13);
    await shell.show(22, 27);
    await shell.userScroll();
    await shell.show(6, 13);

    expect(shell.current()).toBe("S");
  });

  it("drops the pick once its letter scrolls away", async () => {
    const shell = await mountShell();
    await shell.pick("T");
    await shell.show(6, 13);
    await shell.userScroll();

    await shell.show(22, 27);
    expect(shell.current()).toBe("U");
    await shell.show(6, 13);

    expect(shell.current()).toBe("S");
  });

  it("keeps the pick while the jump settles off its letter", async () => {
    const shell = await mountShell();
    await shell.pick("T");
    await shell.show(6, 13);

    // Rows re-packing under the jump, before it re-anchors on T.
    await shell.show(0, 5);
    await shell.show(6, 13);

    expect(shell.current()).toBe("T");
  });

  it("drops the pick when a different result replaces the gallery", async () => {
    const shell = await mountShell();
    await shell.pick("T");
    await shell.show(6, 13);

    shell.galleryRoms.resultEpoch++;
    await flushPromises();

    expect(shell.current()).toBe("S");
  });

  it("ignores rows behind the phone bottom nav when marking the current letter", async () => {
    const shell = await mountShell();
    await shell.pick("T");
    await shell.show(6, 13);
    expect(shell.current()).toBe("T");

    // Row 10, the first T row, is now behind the bottom nav: it is in
    // viewportBounds but not in visibleBounds.
    await shell.userScroll();
    await shell.show(6, 10, 9);

    expect(shell.current()).toBe("S");
  });

  it("hands the phone bottom nav's height to the scroller as its end inset", async () => {
    const { resize } = stubResizeObserver();
    const shell = await mountShell();
    const probe = [
      ...document.body.querySelectorAll<HTMLElement>("div[aria-hidden]"),
    ]
      .filter((el) => el.style.height.includes("--r-bottom-nav-h"))
      .at(-1);
    expect(probe).toBeDefined();

    resize(probe!, 0, 114);
    await flushPromises();

    expect(shell.scroller.props("endInsetPx")).toBe(114);
  });

  it("hands the top bar and list header height to the scroller as its start inset", async () => {
    const { resize } = stubResizeObserver();
    const shell = await mountShell();
    const probe = [
      ...document.body.querySelectorAll<HTMLElement>("div[aria-hidden]"),
    ]
      .filter((el) => el.style.height === "var(--r-nav-h)")
      .at(-1);
    expect(probe).toBeDefined();

    resize(probe!, 0, 56);
    await flushPromises();

    expect(shell.scroller.props("startInsetPx")).toBe(
      56 + LIST_HEADER_HEIGHT_PX,
    );
  });
});
