import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import DocsLink from "./DocsLink.vue";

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
