// An HTML5 game shares this origin's localStorage with RomM. Its entries are put in
// for the launch, told apart from RomM's by key, and taken out when it ends.
// The game picks its own keys, so they cannot be scoped to the user.
/* eslint-disable romm/no-unscoped-local-storage */
import { onStorageCleared } from "./storageClearGuard";

export type Html5Storage = Record<string, string>;

// Lists the running game's keys, to clear what a closed or crashed tab left behind.
const GAME_KEYS_KEY = "romm.html5-game-keys";

export interface Html5StorageSession {
  /** What the game has stored, in a stable order. */
  read: () => Html5Storage;
  /** Take the game's entries out, and put back any of RomM's it deleted. */
  end: () => void;
}

function storedEntries(): Html5Storage {
  return Object.fromEntries(
    Object.entries(localStorage).sort(([a], [b]) => (a < b ? -1 : 1)),
  );
}

function clearLeftovers() {
  const held = localStorage.getItem(GAME_KEYS_KEY);
  if (held === null) return;
  localStorage.removeItem(GAME_KEYS_KEY);
  try {
    const keys: unknown = JSON.parse(held);
    if (!Array.isArray(keys)) return;
    for (const key of keys) localStorage.removeItem(String(key));
  } catch {
    // An unreadable list names nothing to clear.
  }
}

/** Hand a game its saved entries; call before its page loads. */
export function startHtml5Storage(saved: Html5Storage): Html5StorageSession {
  clearLeftovers();
  const own = storedEntries();

  function restoreOwn() {
    for (const [key, value] of Object.entries(own)) {
      if (localStorage.getItem(key) === null) localStorage.setItem(key, value);
    }
  }

  function read(): Html5Storage {
    const game = Object.fromEntries(
      Object.entries(storedEntries()).filter(
        ([key]) => !Object.hasOwn(own, key) && key !== GAME_KEYS_KEY,
      ),
    );
    const keys = JSON.stringify(Object.keys(game));
    if (localStorage.getItem(GAME_KEYS_KEY) !== keys) {
      try {
        localStorage.setItem(GAME_KEYS_KEY, keys);
      } catch {
        // A game can fill the storage; its entries still sync.
      }
    }
    return game;
  }

  function end() {
    onStorageCleared(null);
    for (const key of Object.keys(read())) localStorage.removeItem(key);
    localStorage.removeItem(GAME_KEYS_KEY);
    restoreOwn();
  }

  onStorageCleared(restoreOwn);
  try {
    for (const [key, value] of Object.entries(saved)) {
      if (!Object.hasOwn(own, key)) localStorage.setItem(key, value);
    }
    read();
  } catch (error) {
    end();
    throw error;
  }
  return { read, end };
}

export function encodeHtml5Storage(storage: Html5Storage): Uint8Array {
  return new TextEncoder().encode(JSON.stringify(storage));
}

/** A save's storage, or an empty one when the file is not a storage save. */
export function decodeHtml5Storage(bytes: Uint8Array): Html5Storage {
  try {
    const parsed: unknown = JSON.parse(new TextDecoder().decode(bytes));
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed))
      return {};
    return Object.fromEntries(
      Object.entries(parsed).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string",
      ),
    );
  } catch {
    return {};
  }
}
