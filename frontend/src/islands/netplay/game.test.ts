import { zipSync } from "fflate";
import { describe, expect, it, vi } from "vitest";
import { romFixture } from "@/utils/rom.fixtures";
import { downloadGame, UnreadableGame } from "./game";

const ROM = romFixture({ id: 7, fs_name: "Game.nes" });
const GAME = Uint8Array.from({ length: 300 }, (_, i) => i);

function serve(bytes: Uint8Array) {
  const fetched = vi.fn<typeof fetch>(() =>
    Promise.resolve(
      new Response(bytes.slice() as Uint8Array<ArrayBuffer>, {
        headers: { "content-length": String(bytes.length) },
      }),
    ),
  );
  vi.stubGlobal("fetch", fetched);
  return fetched;
}

describe("downloadGame", () => {
  it("reads the game from the server and names it by its bytes", async () => {
    const fetched = serve(GAME);
    const progress = vi.fn();
    const game = await downloadGame(ROM, [], progress);
    expect(fetched).toHaveBeenCalledWith(
      expect.stringContaining("/api/roms/7/content/"),
    );
    expect(game).toMatchObject({ romId: 7, files: [], name: "Game.nes" });
    expect(game.bytes).toEqual(GAME);
    expect(progress).toHaveBeenLastCalledWith(1);
  });

  it("reads a zipped copy as the game inside it", async () => {
    serve(GAME);
    const bare = await downloadGame(ROM, []);
    serve(zipSync({ "readme.txt": GAME.slice(0, 9), "a/Game.nes": GAME }));
    const zipped = await downloadGame(ROM, []);
    expect(zipped.name).toBe("Game.nes");
    expect(zipped.hash).toBe(bare.hash);
  });

  it("refuses an archive the browser cannot open", async () => {
    serve(Uint8Array.of(0x37, 0x7a, 0xbc, 0xaf, 0x27, 0x1c));
    await expect(downloadGame(ROM, [])).rejects.toBeInstanceOf(UnreadableGame);
  });
});
