import { afterEach, describe, expect, it } from "vitest";
import { nextTick } from "vue";
import { useDocumentRtl } from "@/composables/useDocumentRtl";

describe("useDocumentRtl", () => {
  afterEach(() => {
    document.documentElement.dir = "ltr";
  });

  it("follows the dir attribute on <html>", async () => {
    const rtl = useDocumentRtl();
    expect(rtl.value).toBe(false);

    document.documentElement.dir = "rtl";
    await new Promise((resolve) => setTimeout(resolve));
    await nextTick();
    expect(rtl.value).toBe(true);
  });
});
