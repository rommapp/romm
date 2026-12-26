// Shared join-confirm flow for a multiplayer streaming session: the game
// details page (an existing session on the ROM being viewed, via
// useGameActions) and the Home page's live-sessions row (LiveSessionCard)
// both route through this so the dialog copy and the post-confirm
// navigation stay in one place.
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import { useConfirm } from "@/app/composables/useConfirm";
import { playerPath } from "@/app/game-actions/playerPath";

export interface JoinStreamTarget {
  romId: number;
  romName: string;
  hostUsername: string | null;
  // A pool holds a session per container, so the one being joined has to be
  // named rather than left to the backend to pick.
  container: string | null;
}

interface JoinStreamDeps {
  t: ReturnType<typeof useI18n>["t"];
  router: ReturnType<typeof useRouter>;
  confirm: ReturnType<typeof useConfirm>;
}

// Takes its dependencies rather than calling the composables itself: a caller
// that already holds them (useGameActions, instantiated once per action button
// and so several times per gallery row) would otherwise pay for a second i18n
// composer per instance.
export async function confirmJoinStream(
  { t, router, confirm }: JoinStreamDeps,
  target: JoinStreamTarget,
): Promise<void> {
  const ok = await confirm({
    title: target.hostUsername
      ? t("rom.confirm-join-title-of", { user: target.hostUsername })
      : t("rom.confirm-join-title"),
    body: t("rom.confirm-join-body", { name: target.romName }),
    confirmText: t("rom.join-session"),
  });
  if (!ok) return;
  const query = new URLSearchParams({ join: "1" });
  if (target.container) query.set("container", target.container);
  void router.push(`${playerPath(target.romId, "stream")}?${query}`);
}

export function useJoinStreamConfirm() {
  const { t } = useI18n();
  const router = useRouter();
  const confirm = useConfirm();

  return {
    joinStream: (target: JoinStreamTarget) =>
      confirmJoinStream({ t, router, confirm }, target),
  };
}
