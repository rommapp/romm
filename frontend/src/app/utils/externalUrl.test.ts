import { describe, expect, it } from "vitest";
import { webUrl } from "@/app/utils/externalUrl";

describe("webUrl", () => {
  it("keeps web addresses", () => {
    expect(webUrl("https://example.org/a?b=1")).toBe(
      "https://example.org/a?b=1",
    );
    expect(webUrl("http://example.org")).toBe("http://example.org");
  });

  it.each([
    "javascript:alert(1)",
    " javascript:alert(1)",
    "java\nscript:alert(1)",
    "data:text/html,x",
    "/relative",
    "",
    null,
    undefined,
  ])("drops %j", (url) => {
    expect(webUrl(url)).toBeNull();
  });
});
