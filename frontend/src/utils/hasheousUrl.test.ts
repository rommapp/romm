import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import storeHeartbeat from "@/stores/heartbeat";
import { hasheousPageUrl } from "./hasheousUrl";

function configure(url: string) {
  const heartbeat = storeHeartbeat();
  heartbeat.value = {
    ...heartbeat.value,
    METADATA_SOURCES: {
      ...heartbeat.value.METADATA_SOURCES,
      HASHEOUS_URL: url,
    },
  };
}

describe("hasheousPageUrl", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it.each(["game", "platform"] as const)(
    "links a %s on the configured server",
    (type) => {
      configure("http://hasheous.lan:8080");

      expect(hasheousPageUrl(type, 42)).toBe(
        `http://hasheous.lan:8080/index.html?page=dataobjectdetail&type=${type}&id=42`,
      );
    },
  );

  it("links the public server when none is known", () => {
    configure("");

    expect(hasheousPageUrl("game", 42)).toBe(
      "https://hasheous.org/index.html?page=dataobjectdetail&type=game&id=42",
    );
  });
});
