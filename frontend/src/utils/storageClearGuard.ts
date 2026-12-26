// Browsers call a window's storage listeners in the order they were added, and VueUse
// resets every stored setting to its default on a clear, so this one is added first.
/* eslint-disable romm/no-unscoped-local-storage */

let onCleared: (() => void) | null = null;

/** Have `restore` run when another document, such as a game's frame, clears storage. */
export function onStorageCleared(restore: (() => void) | null) {
  onCleared = restore;
}

window.addEventListener("storage", (event) => {
  // Only clear() sends a null key.
  if (event.storageArea !== localStorage || event.key !== null) return;
  event.stopImmediatePropagation();
  onCleared?.();
});
