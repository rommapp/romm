import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import storeConfig from "@/app/stores/config";
import { hasheousGameUrl } from "./hasheousUrl";

describe("hasheousGameUrl", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it.each([
    ["http://hasheous.lan:8080", "http://hasheous.lan:8080"],
    ["", "https://hasheous.org"],
  ])("with '%s' configured, links to %s", (configured, origin) => {
    storeConfig().config.HASHEOUS_URL = configured;

    expect(hasheousGameUrl(42)).toBe(
      `${origin}/index.html?page=dataobjectdetail&type=game&id=42`,
    );
  });
});
