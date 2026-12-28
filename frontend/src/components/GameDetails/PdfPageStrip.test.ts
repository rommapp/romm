import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import type { PDFDocumentProxy } from "@/utils/pdfjs";
import PdfPageStrip from "./PdfPageStrip.vue";

vi.mock("vue-i18n");
vi.mock("@/utils/pdfjs", () => ({}));

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);
});

function mountStrip(numPages: number, page = 1) {
  return mount(PdfPageStrip, {
    props: {
      document: { numPages, getPage: vi.fn<PDFDocumentProxy["getPage"]>() },
      page,
    },
  });
}

describe("PdfPageStrip", () => {
  it("mounts only the thumbnails near its view", async () => {
    const wrapper = mountStrip(5000);
    await nextTick();

    const thumbnails = wrapper.findAll("button");
    expect(thumbnails.length).toBeGreaterThan(0);
    expect(thumbnails.length).toBeLessThan(20);
  });

  it("opens at the current page", async () => {
    const wrapper = mountStrip(5000, 3000);
    await nextTick();

    expect(wrapper.find("[aria-current='page']").text()).toBe("3000");
  });

  it("asks for the page of a clicked thumbnail", async () => {
    const wrapper = mountStrip(5);
    await nextTick();

    await wrapper.findAll("button")[1]!.trigger("click");

    expect(wrapper.emitted("select")).toEqual([[2]]);
  });
});
