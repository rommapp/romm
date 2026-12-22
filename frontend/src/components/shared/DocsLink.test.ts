import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import DocsLink from "./DocsLink.vue";
import DocsTabNav from "./DocsTabNav.vue";

vi.mock("vue-i18n", () => ({
  useI18n: () => ({
    t: (key: string, params?: { topic: string }) => `${key} ${params?.topic}`,
  }),
}));

describe("DocsLink", () => {
  it("opens its docs page in a new tab, named after its topic", () => {
    const link = mount(DocsLink, {
      props: { docs: "scan-modes", topic: "Scan type" },
    }).get("a");

    expect(link.attributes("href")).toBe(
      "https://docs.romm.app/latest/administration/scanning-and-watcher/#scan-modes",
    );
    expect(link.attributes("target")).toBe("_blank");
    expect(link.attributes("rel")).toBe("noopener noreferrer");
    expect(link.attributes("aria-label")).toContain("Scan type");
  });
});

describe("DocsTabNav", () => {
  const props = {
    items: [
      { id: "notes", label: "Notes" },
      { id: "media", label: "Media" },
    ],
    docs: { notes: "notes" as const },
  };

  it("links to the selected tab's docs, outside the tablist", () => {
    const wrapper = mount(DocsTabNav, {
      props: { ...props, modelValue: "notes" },
    });
    expect(wrapper.get("a").attributes("href")).toMatch(/using\/notes\/$/);
    expect(wrapper.find("[role=tablist] a").exists()).toBe(false);
  });

  it("shows no link on a tab without docs", () => {
    const wrapper = mount(DocsTabNav, {
      props: { ...props, modelValue: "media" },
    });
    expect(wrapper.find("a").exists()).toBe(false);
  });
});
