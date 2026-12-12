// Image URLs for an Active Sessions entry, shared by the Activity view and the
// Home Playing now widget.
import { useWebpSupport } from "@/composables/useWebpSupport";
import type { ActivityEntry } from "@/services/api/activity";
import { FRONTEND_RESOURCES_PATH } from "@/utils";
import { userAvatarUrl } from "@/utils/userAvatar";

export function useActivityImages(): {
  coverArtSrc: (entry: ActivityEntry) => string | null;
  avatarSrc: (entry: ActivityEntry) => string;
} {
  const { toWebp } = useWebpSupport();

  /** The cover URL, or null so GameCover paints its own placeholder. */
  function coverArtSrc(entry: ActivityEntry): string | null {
    if (!entry.rom_cover_path) return null;
    return `${FRONTEND_RESOURCES_PATH}/${toWebp(entry.rom_cover_path)}`;
  }

  // ActivityEntry has no `updated_at`, and an avatar doesn't change during a
  // session, so the URL needs no cache-busting.
  function avatarSrc(entry: ActivityEntry): string {
    return userAvatarUrl({
      userId: entry.user_id,
      avatarPath: entry.avatar_path,
      updatedAt: undefined,
    });
  }

  return { coverArtSrc, avatarSrc };
}
