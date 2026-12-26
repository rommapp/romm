import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  openParchment,
  parchmentDocument,
  parchmentStorageId,
  type ParchmentWindow,
} from "@/app/games/_rom/players/_parchment/parchmentPlayer";

const ID = parchmentStorageId(1, 7);

// Stands in for Parchment's own file dialog: files plus their modified times.
const files = new Map<string, { bytes: Uint8Array; mtime: number }>();
const dialog = {
  init: vi.fn(() => Promise.resolve()),
  read: vi.fn((path: string) =>
    Promise.resolve(files.get(path)?.bytes ?? null),
  ),
  write: vi.fn((written: Record<string, Uint8Array>) => {
    for (const [path, bytes] of Object.entries(written))
      files.set(path, { bytes, mtime: 9000 });
    return Promise.resolve();
  }),
  delete: vi.fn((path: string) => {
    files.delete(path);
    return Promise.resolve();
  }),
};
const loadUploadedFile = vi.fn((_file: File) => Promise.resolve());

function frame(): ParchmentWindow {
  return {
    File,
    localStorage: {
      getItem: (key: string) =>
        key === `${ID}-dialog_metadata`
          ? JSON.stringify(
              Object.fromEntries(
                [...files].map(([path, { mtime }]) => [path, { mtime }]),
              ),
            )
          : null,
    },
    parchment: {
      options: { Dialog: dialog },
      load_uploaded_file: loadUploadedFile,
    },
  };
}

function hold(path: string, content: number, mtime = 1000) {
  files.set(path, { bytes: new Uint8Array([content]), mtime });
}

beforeEach(() => files.clear());

describe("parchmentDocument", () => {
  it("scopes storage to the game and user, and waits to be started", () => {
    const page = parchmentDocument(ID, false);

    expect(page).toContain('"dialog_localStorage_id":"romm-parchment-1-7"');
    expect(page).toContain('"auto_launch":0');
    expect(page).toContain('"use_proxy":0');
    expect(page).toContain('data-theme="light"');
  });
});

describe("the frame's content policy", () => {
  it("allows only Parchment's files and the page's own inline script", () => {
    const page = parchmentDocument(ID, false);
    const nonce = /<script nonce="(\d+)">/.exec(page)?.[1];
    const policy = /Content-Security-Policy" content="([^"]+)"/.exec(page)?.[1];

    expect(nonce).toBeDefined();
    expect(policy).toContain(
      `script-src 'nonce-${nonce}' ${location.origin}/assets/parchment/web/ 'wasm-unsafe-eval';`,
    );
    expect(policy).not.toMatch(/script-src[^;]*unsafe-inline/);
  });

  it("denies everything else that is not Parchment's own", () => {
    const page = parchmentDocument(ID, false);
    const policy = /Content-Security-Policy" content="([^"]+)"/.exec(page)?.[1];

    expect(policy).toContain("default-src 'none'");
    expect(policy).toContain("form-action 'none'");
    expect(policy).toContain(
      `connect-src ${location.origin}/assets/parchment/web/;`,
    );
    expect(policy).toContain(
      `img-src ${location.origin}/assets/parchment/web/ blob:;`,
    );
  });
});

describe("openParchment", () => {
  it("waits for Parchment to start after the page loads", async () => {
    const view = frame();
    const launcher = view.parchment!;
    delete view.parchment;
    view.jQuery = (ready) => {
      setTimeout(() => {
        view.parchment = launcher;
        ready();
      });
    };

    await expect(openParchment(view, ID)).resolves.toBeDefined();
  });

  it("fails when Parchment's files are missing", async () => {
    const view = frame();
    delete view.parchment;

    await expect(openParchment(view, ID)).rejects.toThrow("did not load");
  });

  it("reads saves and game data, but not transcripts", async () => {
    hold("/usr/story/cave.glksave", 1);
    hold("/usr/story/progress.glkdata", 2);
    hold("/usr/shared/other.glksave", 3);
    hold("/usr/story/log.txt", 4);
    const player = await openParchment(frame(), ID);

    const saves = await player.readSaves();

    expect(saves.map(({ slot, fileName }) => [slot, fileName])).toEqual([
      ["cave.glksave", "cave.glksave"],
      ["progress.glkdata", "progress.glkdata"],
      ["/usr/shared/other.glksave", "other.glksave"],
    ]);
    expect(saves[0]).toMatchObject({
      bytes: new Uint8Array([1]),
      updatedAt: 1000,
    });
  });

  it("reads a save whose typed name has its own extension", async () => {
    hold("/usr/story/Chapter 1.5", 1);
    hold("/usr/story/folder/.dir", 2);
    const player = await openParchment(frame(), ID);

    const saves = await player.readSaves();

    expect(saves.map(({ slot }) => slot)).toEqual(["Chapter 1.5"]);
  });

  it("unpacks a save again only once it changed", async () => {
    hold("/usr/story/cave.glksave", 1);
    const player = await openParchment(frame(), ID);

    await player.readSaves();
    await player.readSaves();
    expect(dialog.read).toHaveBeenCalledTimes(1);

    hold("/usr/story/cave.glksave", 5, 2000);
    const [save] = await player.readSaves();
    expect(save!.bytes).toEqual(new Uint8Array([5]));
  });

  it("restores what differs and removes what sync dropped", async () => {
    hold("/usr/story/same.glksave", 1);
    hold("/usr/story/old.glksave", 2);
    hold("/usr/story/gone.glksave", 3);
    const player = await openParchment(frame(), ID);

    await player.restoreSaves([
      { slot: "same.glksave", bytes: new Uint8Array([1]) },
      { slot: "old.glksave", bytes: new Uint8Array([8]) },
      { slot: "/usr/shared/new.glksave", bytes: new Uint8Array([9]) },
    ]);

    expect(dialog.delete.mock.calls).toEqual([["/usr/story/gone.glksave"]]);
    expect(dialog.write).toHaveBeenCalledWith({
      "/usr/story/old.glksave": new Uint8Array([8]),
      "/usr/shared/new.glksave": new Uint8Array([9]),
    });
  });

  it("hands over the story as a file", async () => {
    const player = await openParchment(frame(), ID);

    await player.play({ fileName: "story.z5", bytes: new Uint8Array([3, 4]) });

    const file = loadUploadedFile.mock.calls[0]![0];
    expect(file.name).toBe("story.z5");
    expect(new Uint8Array(await file.arrayBuffer())).toEqual(
      new Uint8Array([3, 4]),
    );
  });
});
