/* eslint-disable vue/one-component-per-file */
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, nextTick, ref } from "vue";
import {
  type BackgroundArtPreview,
  provideBackgroundArt,
  type SetBackgroundArt,
  useBackgroundArt,
  useBackgroundArtPreview,
} from "./useBackgroundArt";

function mountLayout() {
  let set: SetBackgroundArt = () => undefined;
  let card!: BackgroundArtPreview;
  const showView = ref(true);
  const showCard = ref(true);
  const View = defineComponent({
    setup() {
      set = useBackgroundArt();
      return () => h("div");
    },
  });
  const Card = defineComponent({
    setup() {
      card = useBackgroundArtPreview();
      return () => h("div");
    },
  });
  let layers!: ReturnType<typeof provideBackgroundArt>;
  const Layout = defineComponent({
    setup() {
      layers = provideBackgroundArt();
      return () =>
        h("div", [showView.value && h(View), showCard.value && h(Card)]);
    },
  });
  const wrapper = mount(Layout);
  const shown = () =>
    layers.activeLayer.value === "a"
      ? layers.layerA.value
      : layers.layerB.value;
  return { wrapper, set, card: () => card, shown, showView, showCard };
}

describe("provideBackgroundArt", () => {
  beforeEach(() =>
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] }),
  );

  it("cross-fades to the latest art once the pointer dwells", () => {
    const { card, shown } = mountLayout();

    card().preview("a.png");
    vi.advanceTimersByTime(40);
    card().preview("b.png");
    vi.advanceTimersByTime(79);
    expect(shown()).toBeNull();

    vi.advanceTimersByTime(1);
    expect(shown()).toBe("b.png");
  });

  it("drops a pending swap when the shown art is asked for again", () => {
    const { set, shown } = mountLayout();
    set("a.png");
    vi.advanceTimersByTime(80);

    set("b.png");
    set("a.png");
    vi.advanceTimersByTime(80);

    expect(shown()).toBe("a.png");
  });

  it("drops a pending swap on unmount", () => {
    const { wrapper, set, shown } = mountLayout();

    set("a.png");
    wrapper.unmount();
    vi.advanceTimersByTime(80);

    expect(shown()).toBeNull();
  });

  it("returns to the view's art when a preview ends", () => {
    const { set, card, shown } = mountLayout();
    set("view.png");
    card().preview("card.png");
    vi.advanceTimersByTime(80);
    expect(shown()).toBe("card.png");

    card().end();
    vi.advanceTimersByTime(80);

    expect(shown()).toBe("view.png");
  });

  it("ends a preview when its card unmounts", async () => {
    const { set, card, shown, showCard } = mountLayout();
    set("view.png");
    card().preview("card.png");
    vi.advanceTimersByTime(80);

    showCard.value = false;
    await nextTick();
    vi.advanceTimersByTime(80);

    expect(shown()).toBe("view.png");
  });

  it("keeps the previewed art when no view owns the backdrop", async () => {
    const { set, card, shown, showView } = mountLayout();
    set("view.png");
    showView.value = false;
    await nextTick();

    card().preview("card.png");
    card().end();
    vi.advanceTimersByTime(80);

    expect(shown()).toBe("card.png");
  });

  it("holds the view's new art until the preview ends", () => {
    const { set, card, shown } = mountLayout();
    card().preview("card.png");
    set("view.png");
    vi.advanceTimersByTime(80);
    expect(shown()).toBe("card.png");

    card().end();
    vi.advanceTimersByTime(80);

    expect(shown()).toBe("view.png");
  });
});
