// Runs js-dos in a frame with an origin of its own, since a bundle writes markup
// into js-dos's page. It reaches the app only through the calls below.
import { framePolicy, policyNonce } from "@/utils/framePolicy";
import { toError } from "@/utils/toError";
import frameScript from "./jsDosFrameScript.js?raw";
import type { JsDosRuntime } from "./jsDosRuntime";
import type { BundleDownload } from "./jsDosStorage";

/** Without `allow-same-origin`, so the frame holds no cookie, storage or API of
 *  RomM's. */
export const JSDOS_SANDBOX = "allow-scripts allow-pointer-lock";

/** DOSBox-X is threaded, so the frame shares the page's isolation. */
export const JSDOS_ALLOW = "autoplay; cross-origin-isolated";

/** What the app does for the js-dos in the frame. */
export interface JsDosHost {
  openBundle: () => Promise<BundleDownload>;
  pullChanges: () => Uint8Array | null;
  pushChanges: (changes: Uint8Array) => Promise<void>;
  /** Resolves with the state the stage ended up in. */
  setFullscreen: (on: boolean) => Promise<boolean>;
  writeSetting: (key: string, value: string) => void;
  started: () => void;
  failed: (reason: string) => void;
}

export interface JsDosLaunch {
  runtime: JsDosRuntime;
  bundleUrl: string;
  changesKey: string;
  settings: Record<string, string>;
}

export interface JsDosPlayer {
  /** Save the game; false when js-dos could not. */
  save: () => Promise<boolean>;
  stop: () => void;
  fullscreenChanged: (on: boolean) => void;
  /** Fail what is still waiting on a frame that shows another page. */
  close: () => void;
}

/** The page the frame shows. js-dos waits in it until `startJsDos`. */
export function jsDosDocument(): string {
  const nonce = policyNonce();
  const policy = framePolicy({
    // js-dos evaluates the emulator's own script.
    "script-src": `'nonce-${nonce}' blob: 'unsafe-eval'`,
    "worker-src": "blob:",
    // A bundle can mount a disk image from another server, read without cookies.
    "connect-src": "blob: https: http:",
    "style-src": "blob: 'unsafe-inline'",
    "img-src": "blob: data:",
  });
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8">
${policy}
<style>
html, body, #dos { height: 100%; margin: 0; overflow: hidden }
</style>
</head>
<body>
<div id="dos"></div>
<script nonce="${nonce}">${frameScript}</script>
</body>
</html>`;
}

interface Reply {
  result?: unknown;
  error?: string;
}

/** Start the game in `frame`, which shows `jsDosDocument` and has loaded. */
export function startJsDos(
  frame: Pick<Window, "postMessage">,
  { runtime, ...launch }: JsDosLaunch,
  host: JsDosHost,
): JsDosPlayer {
  const { port1: port, port2: framePort } = new MessageChannel();
  const waiting = new Set<(error: Error) => void>();
  let bundle: BundleDownload | null = null;
  let closed = false;

  async function run(method: string, value: unknown): Promise<unknown> {
    switch (method) {
      case "openBundle":
        bundle = await host.openBundle();
        return { status: bundle.status, size: bundle.size };
      case "readBundle":
        return bundle?.read() ?? null;
      case "pullChanges":
        return host.pullChanges();
      case "pushChanges":
        if (!(value instanceof Uint8Array)) throw new Error("Not a save");
        return host.pushChanges(value);
      case "setFullscreen":
        return host.setFullscreen(value === true);
      case "writeSetting": {
        const setting = value as { key: unknown; value: unknown };
        return host.writeSetting(String(setting.key), String(setting.value));
      }
      case "started":
        return host.started();
      case "failed":
        return host.failed(String(value));
      default:
        throw new Error(`Unknown call: ${method}`);
    }
  }

  async function answer(method: string, value: unknown): Promise<Reply> {
    try {
      return { result: await run(method, value) };
    } catch (error) {
      return { error: toError(error).message };
    }
  }

  port.onmessage = ({
    data,
    ports: [reply],
  }: MessageEvent<{ method: string; value: unknown }>) => {
    void answer(data.method, data.value).then((message) =>
      reply?.postMessage(message),
    );
  };

  function call(method: string, value?: unknown): Promise<unknown> {
    return new Promise((resolve, reject) => {
      if (closed) {
        reject(new Error("The player has stopped"));
        return;
      }
      waiting.add(reject);
      const { port1, port2 } = new MessageChannel();
      port1.onmessage = ({ data }: MessageEvent<Reply>) => {
        port1.close();
        waiting.delete(reject);
        if (data.error === undefined) resolve(data.result);
        else reject(new Error(data.error));
      };
      port.postMessage({ method, value }, [port2]);
    });
  }

  function send(method: string, value?: unknown) {
    call(method, value).catch((error: unknown) => {
      if (!closed) console.error(`[js-dos] ${method} failed`, error);
    });
  }

  // An opaque origin has no name to address, hence the wildcard. The frame has
  // shown nothing but RomM's own page at this point.
  frame.postMessage({ ...launch, files: runtime }, "*", [framePort]);

  return {
    save: async () => (await call("save")) === true,
    stop: () => send("stop"),
    fullscreenChanged: (on) => send("fullscreenChanged", on),
    close: () => {
      closed = true;
      port.close();
      for (const reject of waiting) reject(new Error("The player has stopped"));
      waiting.clear();
    },
  };
}
