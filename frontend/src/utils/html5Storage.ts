// The player's end of public/html5-bridge.js: a sandboxed HTML5 game's
// localStorage, handed over in the frame's name and kept up to date by messages.

export type Html5Storage = Record<string, string>;

const FRAME_NAME_PREFIX = "romm-html5:";
const MESSAGE_TYPE = "romm:html5-storage";
// The bridge refuses writes past this, but a game can post messages of its own.
const MAX_CHARS = 5 * 1024 * 1024;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The frame name a game starts with, readable by its first script. */
export function html5FrameName(storage: Html5Storage): string {
  return FRAME_NAME_PREFIX + JSON.stringify(storage);
}

/**
 * Apply a message from the game's frame.
 *
 * Returns:
 *   The storage after the write, or null when the message is not a valid write.
 */
export function applyHtml5Message(
  storage: Html5Storage,
  message: unknown,
): Html5Storage | null {
  if (!isRecord(message) || message.type !== MESSAGE_TYPE) return null;
  const { key, value } = message;
  if (key === null) return {};
  if (typeof key !== "string") return null;

  const entries = Object.entries(storage).filter(([held]) => held !== key);
  if (typeof value === "string") entries.push([key, value]);
  else if (value !== null) return null;

  const size = entries.reduce((sum, [k, v]) => sum + k.length + v.length, 0);
  return size > MAX_CHARS ? null : Object.fromEntries(entries);
}

export function encodeHtml5Storage(storage: Html5Storage): Uint8Array {
  return new TextEncoder().encode(JSON.stringify(storage));
}

/** A save's storage, or an empty one when the file is not a storage save. */
export function decodeHtml5Storage(bytes: Uint8Array): Html5Storage {
  try {
    const parsed: unknown = JSON.parse(new TextDecoder().decode(bytes));
    if (!isRecord(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string",
      ),
    );
  } catch {
    return {};
  }
}
