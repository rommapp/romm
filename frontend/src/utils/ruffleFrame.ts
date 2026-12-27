// Runs Ruffle inside a same-origin frame, whose content policy decides what a
// Flash game can load. The frame shares RomM's localStorage, where Ruffle keeps
// a game's saves.
import type { RuffleSourceAPI } from "@/types/ruffle";

const ASSETS = "/assets/ruffle/";
const RUFFLE_VERSION = "0.2.0-nightly.2025.8.14";
// For slim images and the dev server, which ship no local copy.
const CDN_ASSETS = `https://unpkg.com/@ruffle-rs/ruffle@${RUFFLE_VERSION}/`;

/** What the frame may do. A game's links open in a tab of their own, and
 *  Ruffle asks through a dialog before it follows one. */
export const RUFFLE_SANDBOX = [
  "allow-scripts",
  "allow-same-origin",
  "allow-modals",
  "allow-popups",
  "allow-popups-to-escape-sandbox",
  "allow-downloads",
  "allow-pointer-lock",
].join(" ");

/** The part of the frame's window that the player uses. */
export interface RuffleWindow {
  document: Document;
  RufflePlayer?: { newest?: () => RuffleSourceAPI | null };
}

// A path may hold characters that would end a policy source or the attribute.
function sourceOf(url: string): string {
  const { origin, pathname } = new URL(url, document.baseURI);
  return (
    origin +
    pathname.replace(
      /[;,&'"<>]/g,
      (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`,
    )
  );
}

// Requests from the frame carry the player's session, so a game reaches its own
// file and Ruffle's, and no other address.
function contentPolicy(swfUrl: string): string {
  const assets = `${location.origin}${ASSETS} ${CDN_ASSETS}`;
  return [
    "default-src 'none'",
    `script-src ${assets} 'wasm-unsafe-eval'`,
    `connect-src ${assets} ${sourceOf(swfUrl)}`,
    "style-src 'unsafe-inline'",
    `img-src ${assets} data: blob:`,
    `font-src ${assets} data:`,
    "media-src data: blob:",
    "form-action 'none'",
    "base-uri 'none'",
  ].join("; ");
}

/** The page the frame shows, for the game at `swfUrl`. */
export function ruffleDocument(swfUrl: string): string {
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${contentPolicy(swfUrl)}">
<style>
html, body { height: 100%; margin: 0; overflow: hidden; background: transparent }
body { --splash-screen-background: none }
</style>
<script src="${ASSETS}ruffle.js"></script>
</head>
<body></body>
</html>`;
}

/** The Ruffle that `frame` loaded, or its CDN copy when RomM ships none. */
export async function openRuffle(
  frame: RuffleWindow,
): Promise<RuffleSourceAPI | null> {
  if (!frame.RufflePlayer?.newest) {
    await new Promise<void>((resolve) => {
      const script = frame.document.createElement("script");
      script.src = `${CDN_ASSETS}ruffle.js`;
      script.onload = script.onerror = () => resolve();
      frame.document.head.appendChild(script);
    });
  }
  return frame.RufflePlayer?.newest?.() ?? null;
}
