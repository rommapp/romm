import { afterEach, describe, expect, it } from "vitest";
import { effectScope, nextTick, ref } from "vue";
import { useScrollPadding } from "./useScrollPadding";

describe("useScrollPadding", () => {
  afterEach(() => {
    document.documentElement.style.scrollPaddingTop = "";
    document.documentElement.style.scrollPaddingBottom = "";
  });

  it("gives a scrolling container its insets as custom properties", () => {
    const scope = effectScope();
    const vars = scope.run(() =>
      useScrollPadding({ pageMode: ref(false), start: () => 48, end: () => 0 }),
    );

    expect(vars?.value).toEqual({
      "--r-virtual-scroller-inset-start": "48px",
      "--r-virtual-scroller-inset-end": "0px",
    });
    expect(document.documentElement.style.scrollPaddingTop).toBe("");
    scope.stop();
  });

  it("pads the document in page mode, and restores it when disposed", async () => {
    document.documentElement.style.scrollPaddingTop = "7px";
    const start = ref(56);
    const scope = effectScope();
    const vars = scope.run(() =>
      useScrollPadding({
        pageMode: ref(true),
        start: () => start.value,
        end: () => 64,
      }),
    );

    expect(vars?.value).toEqual({});
    expect(document.documentElement.style.scrollPaddingTop).toBe("56px");
    expect(document.documentElement.style.scrollPaddingBottom).toBe("64px");

    start.value = 90;
    await nextTick();
    expect(document.documentElement.style.scrollPaddingTop).toBe("90px");

    scope.stop();
    expect(document.documentElement.style.scrollPaddingTop).toBe("7px");
    expect(document.documentElement.style.scrollPaddingBottom).toBe("");
  });
});
