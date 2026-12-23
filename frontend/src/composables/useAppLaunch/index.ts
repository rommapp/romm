// Launches games in a RomM app installed on this machine, over romm:// links.
// Opt-in per browser, because a page can't tell whether this machine has one.
import { computed } from "vue";
import { useUserLocalStorage } from "@/composables/useUserLocalStorage";
import { isNativeShell } from "@/services/native";

const enabled = useUserLocalStorage("settings.appLaunch", false);

export function useAppLaunch() {
  // The desktop shell plays games natively, on the platforms it supports.
  const supported = !isNativeShell();
  /** Whether to offer the app at all, before asking anything about the ROM. */
  const offered = computed(() => supported && enabled.value);
  return { enabled, supported, offered };
}

/** The link that plays a ROM in the installed app, from `saveId` when given. */
export function appPlayLink(romId: number, saveId?: number | null): string {
  const link = `romm://play/${romId}`;
  return saveId == null ? link : `${link}?save_id=${saveId}`;
}
