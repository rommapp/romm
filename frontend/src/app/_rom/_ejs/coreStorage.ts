import { userStorage } from "@/lib/composables/useUserLocalStorage";

// The core a game is played with is remembered twice: under the game, and
// under its platform as the default for every other game on that platform.
const gameKey = (romId: number) => `player:${romId}:core`;
const platformKey = (platformSlug: string) => `player:${platformSlug}:core`;

/**
 * The first remembered core the platform still supports, or else the
 * core the instance configures for it, or else its first core, or else null.
 *
 * Each candidate is validated so a core that is no longer offered (renamed
 * upstream, or gated behind netplay, or a typo in config.yml) falls through
 * instead of masking the next.
 */
export function resolveRememberedCore(
  romId: number,
  platformSlug: string,
  supportedCores: readonly string[],
  configuredCore?: string | null,
): string | null {
  return (
    [
      userStorage.getItem(gameKey(romId)),
      userStorage.getItem(platformKey(platformSlug)),
      configuredCore,
    ].find((core): core is string => !!core && supportedCores.includes(core)) ??
    supportedCores[0] ??
    null
  );
}

/** Remember `core` for the game and its platform, or forget both when null. */
export function rememberCore(
  romId: number,
  platformSlug: string,
  core: string | null,
): void {
  for (const key of [gameKey(romId), platformKey(platformSlug)]) {
    if (core) userStorage.setItem(key, core);
    else userStorage.removeItem(key);
  }
}
