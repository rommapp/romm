import { type UnzipFileInfo, unzipSync } from "fflate";
import type { RomFileSchema } from "@/__generated__";
import type { DetailedRom } from "@/app/stores/roms";

// Matches the same names as `IF_STORY_NAME_PATTERN` in `backend/models/rom.py`.
const STORY_FILE =
  /\.(z[1-8]|zlb|zblorb|ulx|glb|gblorb|blb|blorb|hex|gam|t3)$/i;
const HUGO_FILE = /\.hex$/i;
// Often only the pictures or sounds of the story file beside it.
const GENERIC_BLORB_FILE = /\.(blb|blorb)$/i;
// Shared by all the entries tried in one zip. Far above any real story, so a
// crafted zip can't exhaust the tab's memory or freeze it.
const MAX_UNPACKED_BYTES = 256 * 1024 * 1024;
// Finding each one rescans the zip.
const MAX_ZIP_CANDIDATES = 50;

/** A story to hand to Parchment, which chooses the interpreter from the extension. */
export interface ParchmentStory {
  /** Always `story`, so a renamed ROM keeps the folder its saves are in. */
  fileName: string;
  bytes: Uint8Array;
}

/** The story file to fetch alone, or undefined to fetch the ROM as it is. */
export function findStoryFile(rom: DetailedRom): RomFileSchema | undefined {
  const stories = rom.files.filter(
    (file) =>
      file.is_top_level &&
      !file.missing_from_fs &&
      STORY_FILE.test(file.file_name),
  );
  return (
    stories.find((file) => !GENERIC_BLORB_FILE.test(file.file_name)) ??
    stories[0]
  );
}

function startsWith(bytes: Uint8Array, text: string, offset = 0): boolean {
  return [...text].every(
    (char, index) => bytes[offset + index] === char.charCodeAt(0),
  );
}

/** Whether a Blorb's resource index lists a story, which Parchment runs as Z-code or Glulx. */
function blorbHasStory(bytes: Uint8Array): boolean {
  if (bytes.length < 24 || !startsWith(bytes, "RIdx", 12)) return false;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const end = Math.min(24 + view.getUint32(20) * 12, bytes.length - 11);
  for (let entry = 24; entry < end; entry += 12) {
    if (!startsWith(bytes, "Exec", entry) || view.getUint32(entry + 4) !== 0)
      continue;
    const chunk = view.getUint32(entry + 8);
    return startsWith(bytes, "ZCOD", chunk) || startsWith(bytes, "GLUL", chunk);
  }
  return false;
}

// The format is read from the content, since Parchment does not map `.dat`, `.z1`
// and `.z6` to an interpreter that can run them.
function storyExtension(name: string, bytes: Uint8Array): string | null {
  // A Hugo file has no signature, and its first byte can pass for a Z-code version.
  if (HUGO_FILE.test(name)) return "hex";
  if (startsWith(bytes, "Glul")) return "ulx";
  if (startsWith(bytes, "FORM") && startsWith(bytes, "IFRS", 8))
    return blorbHasStory(bytes) ? "blorb" : null;
  if (startsWith(bytes, "TADS2 bin")) return "gam";
  if (startsWith(bytes, "T3-image")) return "t3";
  const zcodeVersion = bytes[0] ?? 0;
  return zcodeVersion >= 1 && zcodeVersion <= 8 ? "z5" : null;
}

function toStory(name: string, bytes: Uint8Array): ParchmentStory | null {
  const extension = storyExtension(name, bytes);
  return extension ? { fileName: `story.${extension}`, bytes } : null;
}

/** Unpack the entry at `position`, since a zip can repeat a name. */
function unzipEntry(zip: Uint8Array, position: number): Uint8Array | undefined {
  let index = 0;
  return Object.values(
    unzipSync(zip, { filter: () => index++ === position }),
  )[0];
}

/** The story in a downloaded file or zip, or null when it has none that Parchment can run. */
export function readStory(
  name: string,
  bytes: Uint8Array,
): ParchmentStory | null {
  if (!startsWith(bytes, "PK\x03\x04")) return toStory(name, bytes);

  const entries: UnzipFileInfo[] = [];
  unzipSync(bytes, {
    filter: (entry) => {
      entries.push(entry);
      return false;
    },
  });
  const candidates = [...entries.entries()].filter(([, entry]) =>
    STORY_FILE.test(entry.name),
  );
  let budget = MAX_UNPACKED_BYTES;
  for (const [position, entry] of candidates.slice(0, MAX_ZIP_CANDIDATES)) {
    if (entry.originalSize > budget) continue;
    budget -= entry.originalSize;
    const unpacked = unzipEntry(bytes, position);
    const story = unpacked ? toStory(entry.name, unpacked) : null;
    if (story) return story;
  }
  return null;
}
