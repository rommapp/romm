import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { stubResizeObserver } from "@/lib/test-utils/resizeObserver";
import PlatformDescription from "./PlatformDescription.vue";

vi.mock("vue-i18n");
vi.mock("@/app/components/shared/asyncMarkdown", () => ({
  AsyncMdPreview: {
    props: { modelValue: { type: String, default: "" } },
    template: "<div class='md'>{{ modelValue }}<a href='#'>link</a></div>",
  },
}));

describe("PlatformDescription", () => {
  let ro: ReturnType<typeof stubResizeObserver>;
  // Expansion is remembered per platform, so each test takes a fresh one.
  let platformId = 0;

  beforeEach(() => {
    ro = stubResizeObserver();
    platformId += 1;
  });

  async function render(contentHeight: number) {
    const wrapper = mount(PlatformDescription, {
      props: { platformId, content: "**Use Dolphin**" },
      attachTo: document.body,
    });
    await nextTick();
    ro.resize(wrapper.get(".r-plat-desc__content").element, 600, contentHeight);
    await nextTick();
    const clip = wrapper.get<HTMLElement>(".r-plat-desc__clip");
    return { wrapper, clip };
  }

  it("hands the text to the Markdown renderer", async () => {
    const { wrapper } = await render(40);
    expect(wrapper.get(".md").text()).toContain("**Use Dolphin**");
  });

  it("shows no toggle when the text fits", async () => {
    const { wrapper } = await render(40);
    expect(wrapper.find("button").exists()).toBe(false);
  });

  it("clips long text until it is expanded, and collapses it again", async () => {
    const { wrapper, clip } = await render(900);
    const toggle = wrapper.get("button");
    expect(clip.element.style.maxHeight).not.toBe("");
    expect(toggle.attributes("aria-expanded")).toBe("false");

    await toggle.trigger("click");
    expect(clip.element.style.maxHeight).toBe("");
    expect(toggle.attributes("aria-expanded")).toBe("true");

    await toggle.trigger("click");
    expect(clip.element.style.maxHeight).not.toBe("");
  });

  it("stays expanded for the same platform after a remount", async () => {
    const first = await render(900);
    await first.wrapper.get("button").trigger("click");
    first.wrapper.unmount();

    const { wrapper, clip } = await render(900);
    expect(clip.element.style.maxHeight).toBe("");

    await wrapper.setProps({ platformId: platformId + 1000 });
    expect(clip.element.style.maxHeight).not.toBe("");
  });

  it.each([
    { where: "below the fold", bottom: 400, expanded: "true" },
    { where: "above the fold", bottom: 50, expanded: "false" },
  ])(
    "sets aria-expanded to $expanded when a link $where is focused",
    async ({ bottom, expanded }) => {
      const { wrapper, clip } = await render(900);
      const link = wrapper.get("a");
      vi.spyOn(clip.element, "getBoundingClientRect").mockReturnValue(
        new DOMRect(0, 0, 600, 120),
      );
      vi.spyOn(link.element, "getBoundingClientRect").mockReturnValue(
        new DOMRect(0, bottom - 20, 50, 20),
      );

      await link.trigger("focusin");

      expect(wrapper.get("button").attributes("aria-expanded")).toBe(expanded);
    },
  );
});
