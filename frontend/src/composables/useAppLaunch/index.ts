// Launching games in a RomM app installed on this machine, over romm:// links.
// Browsers can't tell whether an app handles the scheme, so the user opts in,
// per browser: an app on one machine says nothing about the others.
import { useUserLocalStorage } from "@/composables/useUserLocalStorage";

const enabled = useUserLocalStorage("settings.appLaunch", false);

export function useAppLaunch() {
  return { enabled };
}

/** The link that plays a ROM in the installed app, from a given save if any. */
export function appPlayLink(romId: number, saveId?: number | null): string {
  const link = `romm://play/${romId}`;
  return saveId == null ? link : `${link}?save_id=${saveId}`;
}
