// Runs first in every page of an HTML5 game. The game's frame has no origin of
// its own, where the browser's storage APIs throw, so this stands in for them and
// reports localStorage writes to the player, which keeps them as a save.
// src/utils/html5Storage.ts is the other end.
(() => {
  const FRAME_NAME_PREFIX = "romm-html5:";
  const MESSAGE_TYPE = "romm:html5-storage";
  const MAX_CHARS = 5 * 1024 * 1024;

  // Only the game's own frame carries the saves; a frame inside it does not.
  const synced = window.name.startsWith(FRAME_NAME_PREFIX);

  function heldItems() {
    if (!synced) return [];
    try {
      return Object.entries(
        JSON.parse(window.name.slice(FRAME_NAME_PREFIX.length)),
      );
    } catch {
      return [];
    }
  }

  /**
   * @param {Iterable<[string, string]>} initial
   * @param {(change: { key: string | null, value: string | null }, items: Map<string, string>) => void} onChange
   */
  function createStorage(initial, onChange) {
    const items = new Map(initial);
    const sizeOf = () => {
      let size = 0;
      for (const [key, value] of items) size += key.length + value.length;
      return size;
    };

    const methods = {
      getItem: (/** @type {unknown} */ key) => items.get(String(key)) ?? null,
      setItem: (/** @type {unknown} */ key, /** @type {unknown} */ value) => {
        const name = String(key);
        const text = String(value);
        const held = items.get(name);
        if (held === text) return;
        const freed = held === undefined ? 0 : name.length + held.length;
        if (sizeOf() - freed + name.length + text.length > MAX_CHARS) {
          throw new DOMException("Storage is full", "QuotaExceededError");
        }
        items.set(name, text);
        onChange({ key: name, value: text }, items);
      },
      removeItem: (/** @type {unknown} */ key) => {
        const name = String(key);
        if (items.delete(name)) onChange({ key: name, value: null }, items);
      },
      clear: () => {
        items.clear();
        onChange({ key: null, value: null }, items);
      },
      key: (/** @type {number} */ index) => [...items.keys()][index] ?? null,
    };

    // Games also read and write entries as plain properties.
    const storage = new Proxy(/** @type {Record<string, unknown>} */ ({}), {
      get(_target, key) {
        if (typeof key === "symbol") return undefined;
        if (key === "length") return items.size;
        if (Object.hasOwn(methods, key)) return Reflect.get(methods, key);
        return items.get(key);
      },
      set(_target, key, value) {
        if (typeof key === "symbol") return false;
        methods.setItem(key, value);
        return true;
      },
      has: (_target, key) =>
        key === "length" ||
        Object.hasOwn(methods, key) ||
        items.has(String(key)),
      deleteProperty(_target, key) {
        methods.removeItem(key);
        return true;
      },
      ownKeys: () => [...items.keys()],
      getOwnPropertyDescriptor(_target, key) {
        const value = items.get(String(key));
        if (value === undefined) return undefined;
        return { value, writable: true, enumerable: true, configurable: true };
      },
    });
    return storage;
  }

  const local = createStorage(heldItems(), (change, items) => {
    if (!synced) return;
    // The next page the game opens starts from this name. Set on every write, as
    // a name set while the page is going away is lost.
    window.name = FRAME_NAME_PREFIX + JSON.stringify(Object.fromEntries(items));
    // The parent's origin is unknown here, and a game's saves are no secret to it.
    window.parent.postMessage({ type: MESSAGE_TYPE, ...change }, "*");
  });
  const session = createStorage([], () => {});

  /** @type {Map<string, string>} */
  const cookies = new Map();
  Object.defineProperty(document, "cookie", {
    configurable: true,
    get: () => [...cookies].map(([key, value]) => `${key}=${value}`).join("; "),
    set: (cookie) => {
      const [pair = ""] = String(cookie).split(";");
      const at = pair.indexOf("=");
      cookies.set(pair.slice(0, at).trim(), pair.slice(at + 1).trim());
    },
  });

  // Absent rather than throwing, so a game's own feature checks pick a fallback.
  for (const [name, value] of Object.entries({
    localStorage: local,
    sessionStorage: session,
    indexedDB: undefined,
    caches: undefined,
  })) {
    Object.defineProperty(window, name, { configurable: true, value });
  }
  Reflect.deleteProperty(Navigator.prototype, "serviceWorker");
})();
