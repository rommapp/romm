<script setup lang="ts">
import NewVersionBanner from "@/app/components/Notifications/NewVersionBanner.vue";
import NotificationHost from "@/app/components/Notifications/NotificationHost.vue";
import UploadProgressToast from "@/app/components/Notifications/UploadProgressToast.vue";
import ConfirmDialog from "@/app/components/shared/ConfirmDialog.vue";
import LazyDialog from "@/app/layouts/LazyDialog.vue";

defineOptions({ inheritAttrs: false });

/** Dialogs with several openers, each downloaded when first opened. */
const LAZY_DIALOGS: InstanceType<typeof LazyDialog>["$props"][] = [
  {
    events: ["showEditRomDialog"],
    load: () => import("@/app/components/Dialogs/EditRomDialog.vue"),
  },
  {
    events: ["showDeleteRomDialog"],
    load: () => import("@/app/components/Dialogs/DeleteRomDialog.vue"),
  },
  {
    events: ["showMatchRomDialog"],
    load: () => import("@/app/components/Dialogs/MatchRomDialog.vue"),
  },
  {
    events: ["showRefreshMetadataDialog", "showRefreshMetadataDialogBulk"],
    load: () => import("@/app/components/Dialogs/RefreshMetadataDialog.vue"),
  },
  {
    events: ["showLockFieldsDialog"],
    load: () => import("@/app/components/Dialogs/LockFieldsDialog.vue"),
  },
  {
    events: ["showSearchCoverDialog"],
    load: () => import("@/app/components/Dialogs/SearchCoverDialog.vue"),
  },
  {
    events: ["showQRCodeDialog"],
    load: () => import("@/app/components/Dialogs/ShowQRCodeDialog.vue"),
  },
  {
    events: ["showInstallOnDeviceDialog"],
    load: () => import("@/app/components/Dialogs/InstallOnDeviceDialog.vue"),
  },
  {
    events: ["showCopyDownloadLinkDialog"],
    load: () => import("@/app/components/Dialogs/CopyDownloadLinkDialog.vue"),
  },
  {
    events: ["showManageCollectionsDialog"],
    load: () => import("@/app/components/Dialogs/ManageCollectionsDialog.vue"),
  },
  {
    events: ["showAboutDialog"],
    load: () => import("@/app/layouts/AboutDialog.vue"),
  },
  {
    events: ["showChangelogDialog"],
    load: () => import("@/app/layouts/ChangelogDialog.vue"),
  },
];
</script>

<template>
  <NotificationHost />
  <UploadProgressToast />
  <NewVersionBanner />
  <ConfirmDialog />
  <LazyDialog
    v-for="({ events, load }, i) in LAZY_DIALOGS"
    :key="i"
    :events="events"
    :load="load"
  />
</template>
