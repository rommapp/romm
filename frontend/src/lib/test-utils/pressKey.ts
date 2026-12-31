import { markPadEvent } from "@/lib/utils/gamepad";

/** Dispatches a keydown on `el`, flagged as the gamepad's when `pad` is set. */
export function pressKey(
  el: Element,
  key: string,
  { pad = false } = {},
): KeyboardEvent {
  const event = new KeyboardEvent("keydown", {
    key,
    bubbles: true,
    cancelable: true,
  });
  if (pad) markPadEvent(event);
  el.dispatchEvent(event);
  return event;
}
