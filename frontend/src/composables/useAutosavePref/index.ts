// rommking: Autosave for streamed games. Off by default: exiting still keeps
// the game's own in-game save, it just files no state. On, the single
// "Autosave" slot is overwritten on exit and, when `autosaveMinutes` > 0,
// every that many minutes while playing.
import type { RemovableRef } from "@vueuse/core";
import { useUserLocalStorage } from "@/composables/useUserLocalStorage";

const autosaveOnExit = useUserLocalStorage<boolean>(
  "rommking.stream.autosaveOnExit",
  false,
);
const autosaveMinutes = useUserLocalStorage<number>(
  "rommking.stream.autosaveMinutes",
  10,
);

export function useAutosavePref(): {
  autosaveOnExit: RemovableRef<boolean>;
  autosaveMinutes: RemovableRef<number>;
} {
  return { autosaveOnExit, autosaveMinutes };
}
