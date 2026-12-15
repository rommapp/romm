/** The consoles RomM syncs saves with over FTP, keyed by the device client. */
export const CONSOLES = {
  ps3: { titleKey: "settings.console-ps3", platform: "PS3", ftpPort: 21 },
  ps4: { titleKey: "settings.console-ps4", platform: "PS4", ftpPort: 2121 },
} as const;

export type ConsoleKind = keyof typeof CONSOLES;

/** The console a device client names, or null when it names none. */
export function consoleKindOf(
  client: string | null | undefined,
): ConsoleKind | null {
  return client && Object.hasOwn(CONSOLES, client)
    ? (client as ConsoleKind)
    : null;
}
