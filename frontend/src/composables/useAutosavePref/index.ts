// rommking: "keep a save state when I exit a stream?" Off by default: exiting
// still keeps the game's own in-game save, it just files no state. On, each
// exit overwrites the single "Autosave" slot.
import type { RemovableRef } from "@vueuse/core";
import { useUserLocalStorage } from "@/composables/useUserLocalStorage";

const autosaveOnExit = useUserLocalStorage<boolean>(
  "rommking.stream.autosaveOnExit",
  false,
);

export function useAutosavePref(): { autosaveOnExit: RemovableRef<boolean> } {
  return { autosaveOnExit };
}
