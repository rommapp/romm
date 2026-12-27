import { describe, expect, it, vi } from "vitest";
import type { RuffleSourceAPI } from "@/types/ruffle";
import {
  openRuffle,
  ruffleDocument,
  type RuffleWindow,
} from "@/utils/ruffleFrame";

const SWF = "/api/roms/1/content/game.swf?purpose=play";

function directives(page: string): Map<string, string[]> {
  const policy = /Content-Security-Policy" content="([^"]+)"/.exec(page)?.[1];
  return new Map(
    (policy ?? "").split("; ").map((directive) => {
      const [name = "", ...sources] = directive.split(" ");
      return [name, sources];
    }),
  );
}

describe("ruffleDocument", () => {
  it("lets a game request its own file and Ruffle's, and nothing else", () => {
    const sources = directives(ruffleDocument(SWF)).get("connect-src");

    expect(sources).toEqual([
      `${location.origin}/assets/ruffle/`,
      expect.stringMatching(/^https:\/\/unpkg\.com\/@ruffle-rs\/ruffle@.+\/$/),
      `${location.origin}/api/roms/1/content/game.swf`,
    ]);
  });

  it("denies what it does not name, and any inline script", () => {
    const policy = directives(ruffleDocument(SWF));

    expect(policy.get("default-src")).toEqual(["'none'"]);
    expect(policy.get("form-action")).toEqual(["'none'"]);
    expect(policy.get("script-src")).not.toContain("'unsafe-inline'");
  });

  it("keeps a file name from adding to the policy", () => {
    const page = ruffleDocument(
      "/api/roms/1/content/a;connect-src *,b&quot;'.swf",
    );

    expect(directives(page).get("connect-src")?.at(-1)).toBe(
      `${location.origin}/api/roms/1/content/a%3Bconnect-src%20*%2Cb%26quot%3B%27.swf`,
    );
  });
});

describe("openRuffle", () => {
  const source = {} as RuffleSourceAPI;

  function frame(): RuffleWindow {
    return { document: document.implementation.createHTMLDocument() };
  }

  it("uses the copy RomM ships", async () => {
    const view = { ...frame(), RufflePlayer: { newest: () => source } };

    await expect(openRuffle(view)).resolves.toBe(source);
    expect(view.document.querySelector("script")).toBeNull();
  });

  it("falls back to the pinned CDN copy", async () => {
    const view = frame();
    vi.spyOn(view.document.head, "appendChild").mockImplementation((node) => {
      const script = node as unknown as HTMLScriptElement;
      expect(script.src).toMatch(
        /^https:\/\/unpkg\.com\/@ruffle-rs\/ruffle@[^/]+\/ruffle\.js$/,
      );
      view.RufflePlayer = { newest: () => source };
      script.onload?.(new Event("load"));
      return node;
    });

    await expect(openRuffle(view)).resolves.toBe(source);
  });
});
