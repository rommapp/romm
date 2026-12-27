import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import {
  JSDOS_SANDBOX,
  jsDosDocument,
  startJsDos,
  type JsDosHost,
  type JsDosPlayer,
} from "./jsDosFrame";
import type { JsDosRuntime } from "./jsDosRuntime";

const BUNDLE_URL = "/api/roms/1/content/game.jsdos";

function policyOf(page: string): Record<string, string> {
  const content = /Content-Security-Policy" content="([^"]+)"/.exec(page)![1]!;
  return Object.fromEntries(
    content.split("; ").map((directive) => {
      const [name = "", ...sources] = directive.split(" ");
      return [name, sources.join(" ")];
    }),
  );
}

describe("the frame js-dos runs in", () => {
  it("shares neither RomM's origin nor its windows", () => {
    expect(JSDOS_SANDBOX.split(" ")).toEqual([
      "allow-scripts",
      "allow-pointer-lock",
    ]);
  });

  it("runs only its own script and what the app handed over", () => {
    const page = jsDosDocument();
    const nonce = /<script nonce="(\d+)">/.exec(page)?.[1];

    expect(policyOf(page)).toMatchObject({
      "default-src": "'none'",
      "script-src": `'nonce-${nonce}' blob: 'unsafe-eval'`,
      "worker-src": "blob:",
      "form-action": "'none'",
      "base-uri": "'none'",
    });
  });
});

interface FsChanges {
  urlToKey: (url: string) => Promise<string>;
  pull: (key: string) => Promise<Uint8Array | null>;
  push: (key: string, bytes: Uint8Array) => Promise<void>;
}

interface DosOptions {
  url: string;
  fsChanges: FsChanges;
}

const dos = {
  save: vi.fn(() => Promise.resolve(true)),
  stop: vi.fn(() => Promise.resolve()),
  setNoCloud: vi.fn(),
};
const Dos = vi.fn((_root: Element, _options: DosOptions) => dos);
const networkFetch = vi.fn(() => Promise.resolve(new Response("disk")));

const host = {
  openBundle: vi.fn<JsDosHost["openBundle"]>(),
  pullChanges: vi.fn<JsDosHost["pullChanges"]>(() => null),
  pushChanges: vi.fn<JsDosHost["pushChanges"]>(() => Promise.resolve()),
  setFullscreen: vi.fn<JsDosHost["setFullscreen"]>((on) => Promise.resolve(on)),
  writeSetting: vi.fn<JsDosHost["writeSetting"]>(),
  started: vi.fn<JsDosHost["started"]>(),
  failed: vi.fn<JsDosHost["failed"]>(),
};

let player: JsDosPlayer;
let options: DosOptions;

// The script's stand-ins last as long as its document, so the frame is this test
// file's own and starts once.
beforeAll(async () => {
  document.body.innerHTML = '<div id="dos"></div>';
  vi.spyOn(document.head, "append").mockImplementation((element) => {
    queueMicrotask(() =>
      (element as HTMLScriptElement).onload?.(new Event("load")),
    );
  });
  Object.assign(window, { emulators: {}, Dos, fetch: networkFetch });
  // @ts-expect-error: a plain script, run for what it does to its document.
  await import("./jsDosFrameScript.js");

  player = startJsDos(
    {
      postMessage: (data: unknown, _origin: unknown, ports?: Transferable[]) =>
        window.dispatchEvent(
          new MessageEvent("message", {
            data,
            source: window,
            ports: ports as MessagePort[],
          }),
        ),
    },
    {
      runtime: { "js-dos.js": new Blob(["js-dos"]) } as JsDosRuntime,
      bundleUrl: BUNDLE_URL,
      changesKey: "romm-user-7-rom-1.changes",
      settings: { "jsdos.8.volume": "0.5" },
    },
    host,
  );
  await vi.waitFor(() => expect(host.started).toHaveBeenCalledOnce());
  expect(dos.setNoCloud).toHaveBeenCalledWith(true);
  options = Dos.mock.calls[0]![1];
});

beforeEach(() => {
  host.setFullscreen.mockImplementation((on) => Promise.resolve(on));
  dos.save.mockResolvedValue(true);
});

describe("js-dos in its frame", () => {
  it("reads the bundle through the app", async () => {
    const chunks = [new Uint8Array([1, 2]), new Uint8Array([3])];
    host.openBundle.mockResolvedValue({
      status: 200,
      size: 3,
      read: () => Promise.resolve(chunks.shift() ?? null),
    });

    const response = await window.fetch(BUNDLE_URL);

    expect(response.headers.get("Content-Length")).toBe("3");
    expect([...new Uint8Array(await response.arrayBuffer())]).toEqual([
      1, 2, 3,
    ]);
    expect(networkFetch).not.toHaveBeenCalled();
  });

  it("passes on the status of a bundle the server refuses", async () => {
    host.openBundle.mockResolvedValue({
      status: 404,
      size: 0,
      read: () => Promise.resolve(null),
    });

    expect((await window.fetch(BUNDLE_URL)).status).toBe(404);
  });

  it("leaves other requests to the frame's own origin", async () => {
    await window.fetch("https://disks.example/disk");

    expect(networkFetch).toHaveBeenCalledWith(
      "https://disks.example/disk",
      undefined,
    );
    expect(host.openBundle).not.toHaveBeenCalled();
  });

  it("exchanges the changes with the app", async () => {
    const saved = new Uint8Array([80, 75]);
    host.pullChanges.mockReturnValue(saved);
    const { fsChanges } = options;

    await expect(fsChanges.urlToKey(BUNDLE_URL)).resolves.toBe(
      "romm-user-7-rom-1.changes",
    );
    await expect(fsChanges.pull("key")).resolves.toEqual(saved);
    await fsChanges.push("key", new Uint8Array([4, 5]));

    expect(host.pushChanges).toHaveBeenCalledWith(new Uint8Array([4, 5]));
  });

  it("tells js-dos when its changes were not stored", async () => {
    host.pushChanges.mockRejectedValueOnce(new Error("Save upload failed"));

    await expect(
      options.fsChanges.push("key", new Uint8Array([4])),
    ).rejects.toThrow("Save upload failed");
  });

  it("starts from the kept settings and hands back a changed one", async () => {
    expect(localStorage.getItem("jsdos.8.volume")).toBe("0.5");

    localStorage.setItem("jsdos.8.theme", "dark");

    await vi.waitFor(() =>
      expect(host.writeSetting).toHaveBeenCalledWith("jsdos.8.theme", "dark"),
    );
  });

  it("sees the app's fullscreen as its own", async () => {
    const root = document.getElementById("dos")!;
    const changed = vi.fn();
    document.addEventListener("fullscreenchange", changed);

    await root.requestFullscreen();
    expect(host.setFullscreen).toHaveBeenCalledWith(true);
    player.fullscreenChanged(true);
    await vi.waitFor(() => expect(changed).toHaveBeenCalledOnce());
    expect(document.fullscreenElement).toBe(root);

    host.setFullscreen.mockResolvedValue(false);
    await expect(root.requestFullscreen()).rejects.toThrow("denied");
  });

  it("answers the app's save with js-dos's own result", async () => {
    await expect(player.save()).resolves.toBe(true);
    dos.save.mockResolvedValue(false);
    await expect(player.save()).resolves.toBe(false);
  });

  it("fails a save that waits on a closed player", async () => {
    dos.save.mockReturnValue(new Promise(() => undefined));
    const saving = player.save();

    player.close();

    await expect(saving).rejects.toThrow("stopped");
    await expect(player.save()).rejects.toThrow("stopped");
  });
});
