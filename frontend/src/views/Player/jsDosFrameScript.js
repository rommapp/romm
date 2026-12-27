// Runs js-dos inside its frame (see jsDosFrame.ts, which inlines this file). The
// frame has an origin of its own, so it has no storage and none of RomM's files:
// stand-ins for the browser APIs js-dos calls ask the app for them instead.
(() => {
  /** Let `port` call `methods`, and return a function that calls the app's. */
  function connect(port, methods) {
    port.onmessage = async ({ data: { method, value }, ports: [reply] }) => {
      try {
        reply.postMessage({ result: await methods[method](value) });
      } catch (error) {
        reply.postMessage({ error: String(error?.message ?? error) });
      }
    };
    return (method, value, transfer = []) =>
      new Promise((resolve, reject) => {
        const { port1, port2 } = new MessageChannel();
        port1.onmessage = ({ data }) => {
          port1.close();
          if (data.error === undefined) resolve(data.result);
          else reject(new Error(data.error));
        };
        port.postMessage({ method, value }, [port2, ...transfer]);
      });
  }

  function keepSettings(saved, app) {
    const settings = new Map(Object.entries(saved));
    Object.defineProperty(window, "localStorage", {
      value: {
        get length() {
          return settings.size;
        },
        key: (index) => [...settings.keys()][index] ?? null,
        getItem: (key) => settings.get(key) ?? null,
        setItem: (key, value) => {
          settings.set(key, String(value));
          void app("writeSetting", { key, value: String(value) });
        },
        removeItem: (key) => settings.delete(key),
      },
    });
  }

  function serveFiles(files, bundleUrl, app) {
    const urls = new Map(
      Object.entries(files).map(([path, blob]) => [
        path,
        URL.createObjectURL(blob),
      ]),
    );
    const urlOf = (url) => urls.get(String(url)) ?? url;

    async function fetchBundle() {
      const { status, size } = await app("openBundle");
      if (status !== 200) return new Response(null, { status });
      const body = new ReadableStream({
        async pull(controller) {
          const chunk = await app("readBundle");
          if (chunk) controller.enqueue(chunk);
          else controller.close();
        },
      });
      return new Response(body, {
        headers: size ? { "Content-Length": String(size) } : {},
      });
    }

    const { fetch } = window;
    window.fetch = (url, init) =>
      url === bundleUrl ? fetchBundle() : fetch(urlOf(url), init);
    const { open } = XMLHttpRequest.prototype;
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      return open.call(this, method, urlOf(url), ...rest);
    };
    return urlOf;
  }

  // The app puts the whole frame in fullscreen, since the frame cannot ask for
  // that itself before the player has clicked in it.
  function bridgeFullscreen(root, ask) {
    let active = false;
    async function request(on) {
      if ((await ask(on)) !== on) throw new Error("Fullscreen was denied");
    }
    root.requestFullscreen = () => request(true);
    document.exitFullscreen = () => request(false);
    Object.defineProperty(document, "fullscreenElement", {
      get: () => (active ? root : null),
    });
    return (on) => {
      active = on;
      document.dispatchEvent(new Event("fullscreenchange"));
    };
  }

  function load(tag, attributes) {
    return new Promise((resolve, reject) => {
      const element = Object.assign(document.createElement(tag), attributes);
      element.onload = resolve;
      element.onerror = () => reject(new Error("js-dos did not load"));
      document.head.append(element);
    });
  }

  async function start({ files, bundleUrl, changesKey, settings }, port) {
    const root = document.getElementById("dos");
    let dos = null;
    const app = connect(port, {
      fullscreenChanged: bridgeFullscreen(root, (on) =>
        app("setFullscreen", on),
      ),
      save: () => dos?.save() ?? false,
      stop: () => dos?.stop(),
    });

    try {
      keepSettings(settings, app);
      const urlOf = serveFiles(files, bundleUrl, app);
      await load("link", { rel: "stylesheet", href: urlOf("js-dos.css") });
      // js-dos leaves out its own load when this element is there.
      await load("script", {
        id: "emulators-js",
        src: urlOf("emulators/emulators.js"),
      });
      window.emulators.pathPrefix = "emulators/";
      await load("script", { src: urlOf("js-dos.js") });

      // DOSBox-X provides Windows support.
      dos = window.Dos(root, {
        url: bundleUrl,
        backend: "dosboxX",
        backendLocked: true,
        pathPrefix: "emulators/",
        autoStart: true,
        autoSave: true,
        // The changes live in RomM's synced copy, never in js-dos's own storage.
        fsChanges: {
          local: false,
          urlToKey: () => Promise.resolve(changesKey),
          pull: () => app("pullChanges"),
          push: (_key, changes) => {
            const bytes = changes.slice();
            return app("pushChanges", bytes, [bytes.buffer]);
          },
        },
      });
      // Hide the dos.zone cloud integration.
      dos.setNoCloud(true);
      // It missed a change from before it loaded.
      if (document.fullscreenElement) {
        document.dispatchEvent(new Event("fullscreenchange"));
      }
    } catch (error) {
      void app("failed", String(error?.message ?? error));
    }
  }

  window.addEventListener("message", ({ source, data, ports: [port] }) => {
    if (source === window.parent && port) void start(data, port);
  });
})();
