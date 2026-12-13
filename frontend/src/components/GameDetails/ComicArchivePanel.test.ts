import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import ComicArchivePanel from "./ComicArchivePanel.vue";

vi.mock("vue-i18n");

function mountPanel(deletable = false) {
  return mount(ComicArchivePanel, {
    props: {
      url: "/api/roms/9/files/content/issue.cbz?v=1",
      fileName: "issue.cbz",
      deletable,
    },
  });
}

describe("ComicArchivePanel", () => {
  afterEach(() => vi.restoreAllMocks());

  it("downloads the file under its own name", async () => {
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        expect(this.getAttribute("href")).toBe(
          "/api/roms/9/files/content/issue.cbz?v=1",
        );
        expect(this.download).toBe("issue.cbz");
      });
    const wrapper = mountPanel();

    await wrapper.findAll("button")[0]!.trigger("click");

    expect(click).toHaveBeenCalledOnce();
  });

  it("offers delete only when deletable", async () => {
    expect(mountPanel().findAll("button")).toHaveLength(1);

    const wrapper = mountPanel(true);
    const buttons = wrapper.findAll("button");
    expect(buttons).toHaveLength(2);
    await buttons[1]!.trigger("click");
    expect(wrapper.emitted("delete")).toHaveLength(1);
  });
});
