/** Whether `el` lays out right-to-left (the root element when omitted). */
export function isRtl(el: Element = document.documentElement): boolean {
  return el.closest("[dir]")?.getAttribute("dir") === "rtl";
}

/** 1 when the inline end lies to the right of `el`, -1 when it lies left. */
export function inlineSign(el?: Element): 1 | -1 {
  return isRtl(el) ? -1 : 1;
}

/**
 * The step a horizontal arrow key takes along the reading order of `el`.
 *
 * Returns:
 *   1 toward the inline end, -1 toward the start, 0 for any other key.
 */
export function arrowInlineStep(key: string, el?: Element): -1 | 0 | 1 {
  if (key === "ArrowRight") return inlineSign(el);
  if (key === "ArrowLeft") return inlineSign(el) === 1 ? -1 : 1;
  return 0;
}

/** Swaps a floating-ui side so an inline-start anchor lands on the start side. */
export function mirrorPlacement<P extends string>(
  placement: P,
  rtl: boolean,
): P {
  if (!rtl) return placement;
  return placement.replace(/^(left|right)/, (side) =>
    side === "left" ? "right" : "left",
  ) as P;
}
