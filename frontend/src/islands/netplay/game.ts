import { unzipSync } from "fflate";
import type { SimpleRom } from "@/stores/roms";
import { getDownloadPath } from "@/utils/downloadPath";
import { looksLikeZip, saveContentHash } from "@/utils/saveSync/hash";
import type { GameTag } from "./messages";

/** A game's bytes, read from the server and named for the others in the room. */
export interface Cartridge extends GameTag {
  name: string;
  bytes: Uint8Array;
}

/** An archive the browser cannot open, which a core cannot either. */
export class UnreadableGame extends Error {}

const SEALED = [
  [0x37, 0x7a, 0xbc, 0xaf], // 7z
  [0x52, 0x61, 0x72, 0x21], // RAR
];

async function readBody(
  response: Response,
  onProgress: (fraction: number) => void,
): Promise<Uint8Array> {
  const total = Number(response.headers.get("content-length"));
  if (!response.body || !total) {
    return new Uint8Array(await response.arrayBuffer());
  }
  const parts: Uint8Array[] = [];
  let size = 0;
  const reader = response.body.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    size += value.length;
    onProgress(Math.min(1, size / total));
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const part of parts) {
    bytes.set(part, at);
    at += part.length;
  }
  return bytes;
}

/** The game inside a zip: its largest file, past any readme beside it. */
function unpack(name: string, bytes: Uint8Array) {
  if (SEALED.some((magic) => magic.every((byte, i) => bytes[i] === byte))) {
    throw new UnreadableGame(name);
  }
  if (!looksLikeZip(bytes)) return { name, bytes };
  const files = Object.entries(unzipSync(bytes)).filter(
    ([path]) => !path.endsWith("/"),
  );
  const largest = files.sort(([, a], [, b]) => b.length - a.length)[0];
  if (!largest) throw new UnreadableGame(name);
  return { name: largest[0].split("/").at(-1)!, bytes: largest[1] };
}

/** Downloads a game from the RomM server, never from another player. */
export async function downloadGame(
  rom: SimpleRom,
  files: number[],
  onProgress: (fraction: number) => void = () => {},
): Promise<Cartridge> {
  const response = await fetch(
    getDownloadPath({ rom, fileIDs: files, purpose: "play" }),
  );
  if (!response.ok) throw new Error(`The game answered ${response.status}`);
  const fileName =
    files.length === 1
      ? rom.files?.find(({ id }) => id === files[0])?.file_name
      : undefined;
  const game = unpack(
    fileName ?? rom.fs_name,
    await readBody(response, onProgress),
  );
  return {
    ...game,
    romId: rom.id,
    files,
    // SubtleCrypto needs a secure context, which a RomM on a home network rarely has.
    hash: saveContentHash(game.bytes),
  };
}
