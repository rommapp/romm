// Decides what an <iframe> in a user's Markdown becomes. Known video players
// stay embedded, without a way to navigate the app or use the reader's devices.
// Any other page is a link the reader can choose to follow.
import { webUrl } from "@/utils/externalUrl";

/** The player pages of the video sites a note may embed. */
const VIDEO_PLAYERS: Record<string, RegExp> = {
  "www.youtube.com": /^\/embed\//,
  "youtube.com": /^\/embed\//,
  "www.youtube-nocookie.com": /^\/embed\//,
  "player.vimeo.com": /^\/video\//,
  "www.dailymotion.com": /^\/embed\//,
  "geo.dailymotion.com": /^\/player/,
  "player.twitch.tv": /^\/$/,
  "clips.twitch.tv": /^\/embed$/,
  "player.bilibili.com": /^\/player\.html$/,
  "v.qq.com": /^\/txp\/iframe\//,
  "archive.org": /^\/embed\//,
};
const SANDBOX =
  "allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox allow-presentation";
const KEPT_ATTRIBUTES = ["width", "height", "title"];

function embeddedUrl(src: string): URL | null {
  if (!src || !URL.canParse(src, document.baseURI)) return null;
  const url = new URL(src, document.baseURI);
  return webUrl(url.href) ? url : null;
}

function videoFrame(url: URL, source: Element): HTMLIFrameElement {
  const frame = document.createElement("iframe");
  url.protocol = "https:";
  frame.setAttribute("src", url.href);
  for (const name of KEPT_ATTRIBUTES) {
    const value = source.getAttribute(name);
    if (value) frame.setAttribute(name, value);
  }
  frame.setAttribute("sandbox", SANDBOX);
  frame.setAttribute("allow", "fullscreen; picture-in-picture");
  frame.setAttribute("loading", "lazy");
  return frame;
}

/** The safe markup for an opening `<iframe>` tag; empty when it has no page. */
export function renderEmbed(tag: string): string {
  // Parsed apart from the page, so nothing in the tag loads or runs.
  const source = new DOMParser()
    .parseFromString(tag, "text/html")
    .querySelector("iframe");
  const url = embeddedUrl(source?.getAttribute("src") ?? "");
  if (!source || !url) return "";

  if (!url.port && VIDEO_PLAYERS[url.hostname]?.test(url.pathname)) {
    return videoFrame(url, source).outerHTML;
  }
  const link = document.createElement("a");
  link.href = url.href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = url.href;
  return link.outerHTML;
}
