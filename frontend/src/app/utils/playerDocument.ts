// nginx serves the js-dos and Ruffle pages with a content policy, which limits what
// a game can run and load. A document keeps the policy it loaded with, so entering
// or leaving one of these players takes a full page load.

// The router ignores case and a trailing slash, and so does the nginx location.
export const PLAYER_PATH = /^\/rom\/[^/]+\/(jsdos|ruffle)\/?$/i;

function playerOf(path: string): string | null {
  return PLAYER_PATH.exec(path)?.[1]?.toLowerCase() ?? null;
}

/** The path this document was loaded from, whatever the router shows now. */
function loadedPath(): string {
  const [entry] = performance.getEntriesByType("navigation");
  return entry ? new URL(entry.name).pathname : window.location.pathname;
}

/** Load `path` as a new document when this one has another player's policy.
 *  Returns whether it did. */
export function changePlayerDocument(path: string, fullPath: string): boolean {
  const target = playerOf(path);
  if (playerOf(loadedPath()) === target) return false;
  if (target) {
    // Reloaded rather than opened, so Back stays a route change and the player can
    // save first. Coming from Back or Forward, the address is already there.
    if (window.location.pathname !== path) {
      window.history.pushState(null, "", fullPath);
    }
    window.location.reload();
  } else {
    // In place of the player, so Back never re-enters it.
    window.location.replace(fullPath);
  }
  return true;
}
