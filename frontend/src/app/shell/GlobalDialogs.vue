<script setup lang="ts">
import CreateSmartCollectionDialog from "@/app/collections/CreateSmartCollectionDialog.vue";
import ManageCollectionsDialog from "@/app/collections/ManageCollectionsDialog.vue";
import LockFieldsDialog from "@/app/gallery/LockFieldsDialog.vue";
import CopyDownloadLinkDialog from "@/app/game-actions/CopyDownloadLinkDialog.vue";
import DeleteRomDialog from "@/app/game-actions/DeleteRomDialog.vue";
import EditRomDialog from "@/app/game-actions/EditRomDialog.vue";
import InstallOnDeviceDialog from "@/app/game-actions/InstallOnDeviceDialog.vue";
import MatchRomDialog from "@/app/game-actions/MatchRomDialog.vue";
import RefreshMetadataDialog from "@/app/game-actions/RefreshMetadataDialog.vue";
import ShowQRCodeDialog from "@/app/game-actions/ShowQRCodeDialog.vue";
import SearchCoverDialog from "@/app/game-media/SearchCoverDialog.vue";
import AddPhysicalGameDialog from "@/app/games/_platform/AddPhysicalGameDialog.vue";
import DeleteManualDialog from "@/app/games/_rom/details/tabs/media/DeleteManualDialog.vue";
import ManualUploadTargetDialog from "@/app/games/_rom/details/tabs/media/ManualUploadTargetDialog.vue";
import NotificationHost from "@/app/notifications/NotificationHost.vue";
import EmulatorJSCacheDialog from "@/app/play/EmulatorJSCacheDialog.vue";
import LoadSaveStateDialog from "@/app/play/LoadSaveStateDialog.vue";
import ConfirmDialog from "@/app/shared/ConfirmDialog.vue";
import AboutDialog from "@/app/shell/AboutDialog.vue";
import ChangelogDialog from "@/app/shell/ChangelogDialog.vue";
import NewVersionBanner from "@/app/shell/NewVersionBanner.vue";
import UploadProgressToast from "@/app/shell/UploadProgressToast.vue";

defineOptions({ inheritAttrs: false });
</script>

<template>
  <NotificationHost />
  <UploadProgressToast />
  <NewVersionBanner />
  <ConfirmDialog />
  <ManualUploadTargetDialog />
  <DeleteManualDialog />
  <EditRomDialog />
  <DeleteRomDialog />
  <MatchRomDialog />
  <RefreshMetadataDialog />
  <LockFieldsDialog />
  <SearchCoverDialog />
  <ShowQRCodeDialog />
  <InstallOnDeviceDialog />
  <CopyDownloadLinkDialog />
  <ManageCollectionsDialog />
  <CreateSmartCollectionDialog />
  <AddPhysicalGameDialog />
  <AboutDialog />
  <ChangelogDialog />
  <LoadSaveStateDialog />
  <EmulatorJSCacheDialog />
</template>
