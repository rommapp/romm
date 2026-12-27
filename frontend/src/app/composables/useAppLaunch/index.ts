// Launches games in a RomM app installed on this machine, over romm:// links.
// Opt-in per browser, because a page can't tell whether this machine has one.
import { useUserLocalStorage } from "@/lib/composables/useUserLocalStorage";

const enabled = useUserLocalStorage("settings.appLaunch", false);

export function useAppLaunch() {
  return { enabled };
}

/** The link that opens a ROM in the installed app. */
export function appPlayLink(romId: number): string {
  return `romm://play/${romId}`;
}
