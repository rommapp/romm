<script setup lang="ts">
import AboutDialog from "@/app/components/Dialogs/AboutDialog.vue";
import AddPhysicalGameDialog from "@/app/components/Dialogs/AddPhysicalGameDialog.vue";
import ChangelogDialog from "@/app/components/Dialogs/ChangelogDialog.vue";
import CopyDownloadLinkDialog from "@/app/components/Dialogs/CopyDownloadLinkDialog.vue";
import CreateSmartCollectionDialog from "@/app/components/Dialogs/CreateSmartCollectionDialog.vue";
import DeleteManualDialog from "@/app/components/Dialogs/DeleteManualDialog.vue";
import DeleteRomDialog from "@/app/components/Dialogs/DeleteRomDialog.vue";
import EditRomDialog from "@/app/components/Dialogs/EditRomDialog.vue";
import InstallOnDeviceDialog from "@/app/components/Dialogs/InstallOnDeviceDialog.vue";
import LockFieldsDialog from "@/app/components/Dialogs/LockFieldsDialog.vue";
import ManageCollectionsDialog from "@/app/components/Dialogs/ManageCollectionsDialog.vue";
import ManualUploadTargetDialog from "@/app/components/Dialogs/ManualUploadTargetDialog.vue";
import MatchRomDialog from "@/app/components/Dialogs/MatchRomDialog.vue";
import RefreshMetadataDialog from "@/app/components/Dialogs/RefreshMetadataDialog.vue";
import SearchCoverDialog from "@/app/components/Dialogs/SearchCoverDialog.vue";
import ShowQRCodeDialog from "@/app/components/Dialogs/ShowQRCodeDialog.vue";
import NewVersionBanner from "@/app/components/Notifications/NewVersionBanner.vue";
import NotificationHost from "@/app/components/Notifications/NotificationHost.vue";
import UploadProgressToast from "@/app/components/Notifications/UploadProgressToast.vue";
import EmulatorJSCacheDialog from "@/app/components/Player/EmulatorJSCacheDialog.vue";
import LoadSaveStateDialog from "@/app/components/Player/LoadSaveStateDialog.vue";
import ConfirmDialog from "@/app/components/shared/ConfirmDialog.vue";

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
