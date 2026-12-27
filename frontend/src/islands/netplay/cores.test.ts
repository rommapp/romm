import { describe, expect, it } from "vitest";
import { maxPlayersFor } from "./cores";
import { padLayout } from "./pads";

describe("maxPlayersFor", () => {
  it.each([
    ["snes9x", 2],
    ["genesis_plus_gx", 2],
    ["fceumm", 4],
    [null, 4],
  ])("seats as many on %s as its core reads", (core, players) => {
    expect(maxPlayersFor(core)).toBe(players);
  });
});

describe("padLayout", () => {
  const labels = (platform: string) =>
    padLayout("genesis_plus_gx", platform)
      .face.flat()
      .map(({ label }) => label);

  it("gives a Master System its own two buttons", () => {
    expect(labels("sms")).toEqual(["1", "2"]);
    expect(labels("genesis")).toContain("C");
  });
});
