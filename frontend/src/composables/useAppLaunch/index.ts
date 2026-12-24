// Launches games in a RomM app installed on this machine, over romm:// links.
// Opt-in per browser, because a page can't tell whether this machine has one.
import { useUserLocalStorage } from "@/composables/useUserLocalStorage";

const enabled = useUserLocalStorage("settings.appLaunch", false);

export function useAppLaunch() {
  return { enabled };
}

/** The link that plays a ROM in the installed app, from `saveId` when given. */
export function appPlayLink(romId: number, saveId?: number | null): string {
  const link = `romm://play/${romId}`;
  return saveId == null ? link : `${link}?save_id=${saveId}`;
}
