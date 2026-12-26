import { describe, expect, it, vi } from "vitest";
import { computed } from "vue";
import {
  LIST_ROW_DETAIL_HEIGHT_PX,
  LIST_ROW_HEIGHT_PX,
} from "@/app/gallery/games/list/listColumns";
import { runInScope } from "@/lib/test-utils/effectScope";
import { useListExpansion } from "./useListExpansion";

// Reduced motion skips the roll, so the panel lands on its final height in
// one step and the state machine can be read without chasing frames.
vi.mock("@/lib/composables/useReducedMotion", () => ({
  useReducedMotion: () => ({ enabled: computed(() => true) }),
}));

const OPEN_HEIGHT = LIST_ROW_HEIGHT_PX + LIST_ROW_DETAIL_HEIGHT_PX;

describe("useListExpansion", () => {
  it("opens a row's panel and gives it the room", () => {
    const list = runInScope(() => useListExpansion());

    list.toggle(3);

    expect(list.isExpanded(3)).toBe(true);
    expect(list.panelHeight(3)).toBe(LIST_ROW_DETAIL_HEIGHT_PX);
    expect(list.rowHeight(3)).toBe(OPEN_HEIGHT);
  });

  it("leaves every other row alone", () => {
    const list = runInScope(() => useListExpansion());

    list.toggle(3);

    expect(list.panelHeight(4)).toBe(0);
    expect(list.rowHeight(4)).toBe(LIST_ROW_HEIGHT_PX);
  });

  it("opens one row at a time", () => {
    const list = runInScope(() => useListExpansion());

    list.toggle(3);
    list.toggle(7);

    expect(list.isExpanded(3)).toBe(false);
    expect(list.rowHeight(3)).toBe(LIST_ROW_HEIGHT_PX);
    expect(list.rowHeight(7)).toBe(OPEN_HEIGHT);
  });

  it("gives the row its height back when it closes", () => {
    const list = runInScope(() => useListExpansion());
    list.toggle(3);

    list.toggle(3);

    expect(list.isExpanded(3)).toBe(false);
    expect(list.rowHeight(3)).toBe(LIST_ROW_HEIGHT_PX);
  });

  // Rows below an open one are pulled back by whatever the panel has yet to
  // paint, so the two move together without a per-frame height.
  it("reports no shift once the panel has settled", () => {
    const list = runInScope(() => useListExpansion());

    list.toggle(3);

    expect(list.settledPanelHeight(3)).toBe(LIST_ROW_DETAIL_HEIGHT_PX);
    expect(list.shiftPx.value).toBe(0);
  });

  it("reports no shift while nothing is open", () => {
    const list = runInScope(() => useListExpansion());

    expect(list.shiftPx.value).toBe(0);
  });

  it("drops everything when the list underneath changes", () => {
    const list = runInScope(() => useListExpansion());
    list.toggle(3);

    list.collapse();

    expect(list.isExpanded(3)).toBe(false);
    expect(list.rowHeight(3)).toBe(LIST_ROW_HEIGHT_PX);
  });
});
