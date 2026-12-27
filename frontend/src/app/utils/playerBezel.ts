// Where the bezel overlay should live for a given fullscreen state.
//
// EmulatorJS fullscreens its own `#game` container (tagged `.ejs_parent`) via
// the Fullscreen API, which promotes it to the top layer; a bezel that is only
// a sibling of `#game` then vanishes. So when that container is the fullscreen
// element, the bezel must teleport *into* it to keep framing the game. Any
// other (or absent) fullscreen element means render in place over the stage.
export function resolveBezelHost(
  fullscreenElement: Element | null,
): HTMLElement | null {
  if (
    fullscreenElement instanceof HTMLElement &&
    (fullscreenElement.id === "game" ||
      fullscreenElement.classList.contains("ejs_parent"))
  ) {
    return fullscreenElement;
  }
  return null;
}

// Whether the per-game bezel toggle should start on. Bezels default to shown;
// only an explicit "0" (the user hid a bad/misaligned bezel for this game)
// turns it off. Any other value fails safe to shown (#3939).
export function resolveStoredBezelVisible(stored: string | null): boolean {
  return stored !== "0";
}
