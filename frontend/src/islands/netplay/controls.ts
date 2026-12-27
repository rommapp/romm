import { DEFAULT_CONTROLS, type ControlMap } from "@rommapp/netplay";
import type { EjsControlsButton } from "@/__generated__";

/**
 * The player's own mapping for a game: what they set inside EmulatorJS, or else
 * what the instance configures for the core, or else EmulatorJS's defaults.
 */
export function controlsFor(
  romId: number,
  configured: Record<number, Record<number, EjsControlsButton>> | null,
): ControlMap {
  return remapped(romId) ?? configured?.[0] ?? DEFAULT_CONTROLS;
}

/** The mapping EmulatorJS stored for this game, under a key RomM only knows in part. */
function remapped(romId: number): ControlMap | null {
  try {
    // EmulatorJS keeps its settings per browser, without RomM's user scope.
    /* eslint-disable romm/no-unscoped-local-storage */
    const key = Object.keys(localStorage).find(
      (name) => name.startsWith(`ejs-${romId}-`) && name.endsWith("-settings"),
    );
    const stored: unknown = key && JSON.parse(localStorage.getItem(key) ?? "");
    /* eslint-enable romm/no-unscoped-local-storage */
    const controls = (
      stored as { controlSettings?: Record<number, ControlMap> } | undefined
    )?.controlSettings?.[0];
    return controls && Object.keys(controls).length ? controls : null;
  } catch {
    return null;
  }
}
