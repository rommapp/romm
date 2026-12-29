import type { PermissionGroupSchema } from "@/__generated__";
import type { ClientTokenSchema } from "@/app/services/api/client-token";
import type { SimpleRom } from "@/app/stores/roms";
import type { User } from "@/app/stores/users";

export type SnackbarStatus = {
  /** Stable id: useful when deduplicating repeated notifications. */
  id?: number | undefined;
  msg: string;
  /** Auto-dismiss timeout in ms. Defaults to NotificationHost's 3000ms. */
  timeout?: number | undefined;
  /** Override the default icon for the tone. */
  icon?: string | undefined;
  color?: string | undefined;
  /** Artwork shown in place of the icon, e.g. the cover of the game it concerns. */
  image?: string | null | undefined;
};

export type Events = {
  /** Opens ManageCollectionsDialog with the given selection. */
  showManageCollectionsDialog: SimpleRom[];
  /** v2: fired by ManageCollectionsDialog when it closes, so the
   *  GameActionButton that opened it can drop its pinned-hover state. */
  closeManageCollectionsDialog: null;
  showMatchRomDialog: SimpleRom;
  /** v2: `rom` is optional; when provided, the dialog also fetches
   *  per-provider covers via `/search/roms` so the user can pick the
   *  IGDB / MobyGames / Screenscraper / … artwork without going
   *  through the manual-match flow. Collection-cover edits omit it. */
  showSearchCoverDialog: {
    term: string;
    platformId?: number | undefined;
    rom?: SimpleRom | undefined;
  };
  updateUrlCover: string;
  showEditRomDialog: SimpleRom;
  showRefreshMetadataDialog: SimpleRom;
  /** Bulk refresh of multiple ROMs from the SelectionBar. The
   * RefreshMetadataDialog listens to both this and the single event. */
  showRefreshMetadataDialogBulk: SimpleRom[];
  /** Lock or unlock fields on the listed ROMs, or on a platform's. */
  showLockFieldsDialog: { romIds: number[] } | { platformId: number };
  showCopyDownloadLinkDialog: string;
  showDeleteRomDialog: SimpleRom[];
  showCreateUserDialog: null;
  showCreateInviteLinkDialog: void;
  showEditUserDialog: User;
  // v2 permission administration. `null` opens the group form in create mode.
  showGroupFormDialog: PermissionGroupSchema | null;
  snackbarShow: SnackbarStatus;
  refreshDrawer: null;
  showLoadingDialog: {
    loading: boolean;
    scrim: boolean;
  };
  // The QR dialog only reads SimpleRom fields (name, fs_name, extension)
  // and the NDS/download helpers all accept SimpleRom, so gallery surfaces
  // (which only ever hold SimpleRom) can trigger it too.
  showQRCodeDialog: SimpleRom;
  showInstallOnDeviceDialog: SimpleRom;
  showCreateClientTokenDialog: null;
  showEditClientTokenDialog: ClientTokenSchema;
  showRegenerateClientTokenDialog: ClientTokenSchema;
  showAboutDialog: null;
  showChangelogDialog: null;
  // v2 only: generic confirmation dialog. Consumers go through
  // `useConfirm()`; the payload carries an id used to route the result
  // back via the matching `confirmResolved` event.
  showConfirm: {
    id: number;
    title: string;
    body?: string;
    confirmText?: string;
    cancelText?: string;
    tone?: "warning" | "danger";
    requireTyped?: string;
  };
  confirmResolved: { id: number; confirmed: boolean };
};
