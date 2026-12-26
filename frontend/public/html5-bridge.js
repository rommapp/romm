// Stands in for the storage APIs, which throw in an HTML5 game's sandboxed frame,
// and posts localStorage writes to the player's end, src/utils/html5Storage.ts.
(() => {
  // Copies of html5Storage.ts, which a plain script can't import. Its tests run both.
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
      get(target, key) {
        if (key === "length") return items.size;
        if (Object.hasOwn(methods, key)) return Reflect.get(methods, key);
        // The target holds what every object inherits, such as hasOwnProperty.
        return items.get(String(key)) ?? Reflect.get(target, key);
      },
      set(_target, key, value) {
        if (typeof key === "symbol") return false;
        methods.setItem(key, value);
        return true;
      },
      has: (target, key) =>
        key === "length" ||
        Object.hasOwn(methods, key) ||
        items.has(String(key)) ||
        Reflect.has(target, key),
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
    // The next page the game opens reads its saves from this name. It is set on
    // every write because a name set while the page is unloading is lost.
    window.name = FRAME_NAME_PREFIX + JSON.stringify(Object.fromEntries(items));
    // The parent's origin is unknown here, and it is allowed to read the saves.
    window.parent.postMessage({ type: MESSAGE_TYPE, ...change }, "*");
  });
  const session = createStorage([], () => {});

  /** @type {Map<string, string>} */
  const cookies = new Map();
  // A page deletes a cookie by setting it already expired.
  function isExpired(/** @type {string[]} */ attributes) {
    const held = new Map(
      attributes.map((attribute) => {
        const [name = "", ...value] = attribute.split("=");
        return [name.trim().toLowerCase(), value.join("=").trim()];
      }),
    );
    const maxAge = held.get("max-age");
    if (maxAge) return Number(maxAge) <= 0;
    return Date.parse(held.get("expires") ?? "") <= Date.now();
  }
  Object.defineProperty(document, "cookie", {
    configurable: true,
    get: () =>
      [...cookies]
        .map(([key, value]) => (key ? `${key}=${value}` : value))
        .join("; "),
    set: (cookie) => {
      const [pair = "", ...attributes] = String(cookie).split(";");
      const at = pair.indexOf("=");
      const name = pair.slice(0, Math.max(at, 0)).trim();
      if (isExpired(attributes)) cookies.delete(name);
      else cookies.set(name, pair.slice(at + 1).trim());
    },
  });

  // APIs with no stand-in read as undefined instead of throwing, so a game's own
  // feature checks pick a fallback.
  for (const [name, value] of Object.entries({
    localStorage: local,
    sessionStorage: session,
    indexedDB: undefined,
    caches: undefined,
  })) {
    Object.defineProperty(window, name, { configurable: true, value });
  }
  Reflect.deleteProperty(Navigator.prototype, "serviceWorker");

  // The game's own files are cross-origin to its frame, and a canvas, WebGL or
  // Web Audio only takes media that was loaded with CORS.
  for (const { prototype } of [HTMLImageElement, HTMLMediaElement]) {
    const src = Object.getOwnPropertyDescriptor(prototype, "src");
    if (!src?.set) continue;
    const setSrc = src.set;
    Object.defineProperty(prototype, "src", {
      ...src,
      set(value) {
        this.crossOrigin = "anonymous";
        setSrc.call(this, value);
      },
    });
  }
  // An image written in the markup is loaded again once it asks for CORS.
  new MutationObserver((records) => {
    for (const { addedNodes } of records) {
      for (const node of addedNodes) {
        if (!(node instanceof Element)) continue;
        const images = [node, ...node.querySelectorAll("img")];
        for (const image of images) {
          if (image instanceof HTMLImageElement && !image.crossOrigin)
            image.crossOrigin = "anonymous";
        }
      }
    }
  }).observe(document, { childList: true, subtree: true });
})();
