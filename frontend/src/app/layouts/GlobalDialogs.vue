<script setup lang="ts">
import AddPhysicalGameDialog from "@/app/_platform/AddPhysicalGameDialog.vue";
import DeleteManualDialog from "@/app/_rom/MediaTab/DeleteManualDialog.vue";
import ManualUploadTargetDialog from "@/app/_rom/MediaTab/ManualUploadTargetDialog.vue";
import EmulatorJSCacheDialog from "@/app/_rom/_ejs/EmulatorJSCacheDialog.vue";
import LoadSaveStateDialog from "@/app/_rom/_ejs/LoadSaveStateDialog.vue";
import CopyDownloadLinkDialog from "@/app/components/Dialogs/CopyDownloadLinkDialog.vue";
import DeleteRomDialog from "@/app/components/Dialogs/DeleteRomDialog.vue";
import EditRomDialog from "@/app/components/Dialogs/EditRomDialog.vue";
import InstallOnDeviceDialog from "@/app/components/Dialogs/InstallOnDeviceDialog.vue";
import LockFieldsDialog from "@/app/components/Dialogs/LockFieldsDialog.vue";
import ManageCollectionsDialog from "@/app/components/Dialogs/ManageCollectionsDialog.vue";
import MatchRomDialog from "@/app/components/Dialogs/MatchRomDialog.vue";
import RefreshMetadataDialog from "@/app/components/Dialogs/RefreshMetadataDialog.vue";
import SearchCoverDialog from "@/app/components/Dialogs/SearchCoverDialog.vue";
import ShowQRCodeDialog from "@/app/components/Dialogs/ShowQRCodeDialog.vue";
import CreateSmartCollectionDialog from "@/app/components/Gallery/CreateSmartCollectionDialog.vue";
import NewVersionBanner from "@/app/components/Notifications/NewVersionBanner.vue";
import NotificationHost from "@/app/components/Notifications/NotificationHost.vue";
import UploadProgressToast from "@/app/components/Notifications/UploadProgressToast.vue";
import ConfirmDialog from "@/app/components/shared/ConfirmDialog.vue";
import AboutDialog from "@/app/layouts/AboutDialog.vue";
import ChangelogDialog from "@/app/layouts/ChangelogDialog.vue";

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
