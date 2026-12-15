import { describe, expect, it, vi } from "vitest";
import { portNumber, relativeFolderPath } from "./validation";

vi.mock("@/locales", () => ({
  default: { global: { t: (key: string) => key } },
}));

describe("relativeFolderPath", () => {
  it.each(["hack", "hack/v2", "patches/v2/", " cheats "])(
    "accepts %j",
    (value) => {
      expect(relativeFolderPath(value)).toBe(true);
    },
  );

  it.each(["/hack", "a\\b", "../x", "a/../b", "a//b", "a/./b", "."])(
    "rejects %j",
    (value) => {
      expect(relativeFolderPath(value)).toBe("common.invalid-relative-path");
    },
  );
});

describe("portNumber", () => {
  it.each([
    ["21", 21],
    [" 2121 ", 2121],
    [65535, 65535],
  ])("reads %j as %j", (value, expected) => {
    expect(portNumber(value)).toBe(expected);
  });

  it.each(["", "0", "65536", "21.5", "-1", "ftp", null, undefined])(
    "rejects %j",
    (value) => {
      expect(portNumber(value)).toBeNull();
    },
  );
});
