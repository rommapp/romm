import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { LetterRange } from "@/app/components/Gallery/useGalleryVirtualItems";
import SectionStrip from "./SectionStrip.vue";

vi.mock("vue-i18n");

// 2024 holds the first half of 100 roms, then a quarter each.
const RANGES: LetterRange[] = [
  { letter: "2024", start: 0, end: 50 },
  { letter: "2023", start: 50, end: 75 },
  { letter: "Unknown", start: 75, end: 100 },
];

function mountStrip(current = "2023") {
  const wrapper = mount(SectionStrip, {
    props: {
      ranges: RANGES,
      total: 100,
      current,
      label: (section: string) => `label:${section}`,
      jumpLabel: "Jump to section",
    },
  });
  const track = wrapper.get("[role=slider]");
  // A 200px track from the top of the page.
  track.element.getBoundingClientRect = () =>
    ({ top: 0, height: 200, bottom: 200 }) as DOMRect;
  track.element.setPointerCapture = vi.fn();
  track.element.releasePointerCapture = vi.fn();
  return { wrapper, track };
}

function picks(wrapper: ReturnType<typeof mountStrip>["wrapper"]) {
  return (wrapper.emitted("pick") ?? []).map(([section]) => section);
}

describe("SectionStrip", () => {
  it("places each tick where its section starts", () => {
    const { wrapper } = mountStrip();

    const tops = wrapper
      .findAll(".section-strip__tick")
      .map((tick) => (tick.element as HTMLElement).style.top);

    expect(tops).toEqual(["0%", "50%", "75%"]);
  });

  it("leaves the current section's bounds to the bar", () => {
    const { wrapper } = mountStrip("2024");

    const shown = wrapper
      .findAll(".section-strip__tick")
      .filter((tick) => (tick.element as HTMLElement).style.display !== "none")
      .map((tick) => (tick.element as HTMLElement).style.top);

    expect(shown).toEqual(["75%"]);
  });

  it("jumps to the section under a click and follows a drag", async () => {
    const { wrapper, track } = mountStrip();

    await track.trigger("pointerdown", { button: 0, clientY: 120 });
    await track.trigger("pointermove", { clientY: 130 });
    await track.trigger("pointermove", { clientY: 180 });
    await track.trigger("pointerup");

    expect(picks(wrapper)).toEqual(["2023", "Unknown"]);
  });

  it("names the hovered section without jumping", async () => {
    const { wrapper, track } = mountStrip();

    await track.trigger("pointermove", { clientY: 20 });

    expect(wrapper.get(".section-strip__bubble").text()).toBe("label:2024");
    expect(picks(wrapper)).toEqual([]);
  });

  it("steps through the sections from the keyboard", async () => {
    const { wrapper, track } = mountStrip();

    await track.trigger("keydown", { key: "ArrowDown" });
    await track.trigger("keydown", { key: "ArrowUp" });
    await track.trigger("keydown", { key: "Home" });
    await track.trigger("keydown", { key: "End" });

    expect(picks(wrapper)).toEqual(["Unknown", "2024", "2024", "Unknown"]);
  });

  it("reports the current section to assistive tech", () => {
    const { track } = mountStrip();

    expect(track.attributes("aria-valuenow")).toBe("1");
    expect(track.attributes("aria-valuetext")).toBe("label:2023");
  });
});
