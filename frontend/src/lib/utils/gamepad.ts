import { isEditable } from "@/lib/utils/editable";

// Firefox keeps disconnected entries in getGamepads(), and their stale axes
// drift across the press threshold with no input (#3851).
export function isUsablePad(pad: Gamepad | null): pad is Gamepad {
  return pad !== null && pad.connected;
}

export function hasUsablePad(): boolean {
  try {
    return Array.from(navigator.getGamepads?.() ?? []).some(isUsablePad);
  } catch {
    // Throws when a Permissions-Policy blocks the gamepad feature.
    return false;
  }
}

/** The right stick's strongest deflection on each axis across usable pads. */
export function readRightStick(): { x: number; y: number } {
  let x = 0;
  let y = 0;
  for (const pad of navigator.getGamepads?.() ?? []) {
    if (!isUsablePad(pad)) continue;
    // Standard mapping: right stick is axes 2 (X) and 3 (Y).
    const ax = pad.axes[2] ?? 0;
    const ay = pad.axes[3] ?? 0;
    if (Math.abs(ax) > Math.abs(x)) x = ax;
    if (Math.abs(ay) > Math.abs(y)) y = ay;
  }
  return { x, y };
}

const padEvents = new WeakSet<Event>();

/** Flags a synthetic key event as the pad's, for `isPadEvent`. */
export function markPadEvent(event: Event): void {
  padEvents.add(event);
}

/** True when `event` is a key useGamepad dispatched for the pad. */
export function isPadEvent(event: Event): boolean {
  return padEvents.has(event);
}

/** Whether a key is the pad's up or down, which a closed popup field must leave unclaimed. */
export function isPadVerticalMove(evt: KeyboardEvent): boolean {
  return isPadEvent(evt) && (evt.key === "ArrowUp" || evt.key === "ArrowDown");
}

/** An open combobox's aria-activedescendant identifies the option pad A activates. */
export function padActivationTarget(el: Element | null): HTMLElement | null {
  if (!(el instanceof HTMLElement)) return null;
  if (el.getAttribute("aria-expanded") === "true") {
    const id = el.getAttribute("aria-activedescendant");
    const option = id ? document.getElementById(id) : null;
    if (option) return option;
  }
  return isEditable(el) ? null : el;
}
