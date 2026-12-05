<script setup lang="ts">
// UserMenu: the avatar pill in the navbar that opens the v2 quick
// navigator. The dropdown mirrors the SettingsSidebar's information
// architecture so the user has the same mental model in both places:
//
//   • Account: Notifications, Profile, User interface
//   • Library: Library management, Scan settings, Metadata sources,
//                Client API tokens
//   • System: Administration, Server stats
//   • Tools: Jukebox, Controller debug
//   • Actions: Scan, Upload (librarian actions, not settings)
//   • About / Changelog: kept as dialogs (no dedicated views)
//   • Log out
//
// Items inherit the same scope/role gates as their target views so
// unauthorised users don't see options they can't open.
import type { Emitter } from "mitt";
import { getActivePinia, storeToRefs, type StateTree } from "pinia";
import { computed, inject, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import { useCan } from "@/composables/useCan";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RAvatar,
  RBadge,
  RButton,
  RChip,
  RDivider,
  RIcon,
  RMenu,
  RMenuItem,
} from "@/lib";
import { ROUTES } from "@/plugins/router";
import { refetchCSRFToken } from "@/services/api";
import identityApi from "@/services/api/identity";
import { canManageEmulators } from "@/services/native";
import socket from "@/services/socket";
import storeAuth from "@/stores/auth";
import storeHeartbeat from "@/stores/heartbeat";
import storeNotificationInbox from "@/stores/notificationInbox";
import type { Events } from "@/types/emitter";
import { userAvatarUrl } from "@/utils/userAvatar";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const router = useRouter();
const authStore = storeAuth();
const emitter = inject<Emitter<Events>>("emitter");
const snackbar = useSnackbar();
const { user, scopes } = storeToRefs(authStore);
const heartbeat = storeHeartbeat();
const { unreadCount } = storeToRefs(storeNotificationInbox());

const open = ref(false);

const avatarSrc = computed(() =>
  userAvatarUrl({
    userId: user.value?.id,
    avatarPath: user.value?.avatar_path,
    updatedAt: user.value?.updated_at,
  }),
);

const isAdmin = useCan("app.admin");
// `library.scan` is an editor-up capability, so it stands in for
// "editor or admin" without an inline role check (see the `frontend-patterns` skill).
const canSeeChangelog = useCan("library.scan");

const canSeeProfile = computed(
  () => !!user.value?.id && scopes.value.includes("me.write"),
);
const canScan = computed(() => scopes.value.includes("platforms.write"));
const canUpload = computed(() => scopes.value.includes("roms.write"));
const canSeeLibraryMgmt = computed(() =>
  scopes.value.includes("platforms.write"),
);
const canSeeScanSettings = computed(() =>
  scopes.value.includes("platforms.write"),
);
const canSeeConversionSettings = computed(
  () => canSeeScanSettings.value && heartbeat.value.CONVERTO.ENABLED,
);
const canSeeApiTokens = computed(() => scopes.value.includes("me.write"));
// The desktop shell is the page's host or it is not, for the whole session.
const canSeeDesktopEmulators = canManageEmulators();
const canSeeDevices = computed(() => scopes.value.includes("devices.read"));
const canSeeAdmin = computed(() => scopes.value.includes("users.write"));

function showAbout() {
  open.value = false;
  emitter?.emit("showAboutDialog", null);
}

function showChangelog() {
  open.value = false;
  emitter?.emit("showChangelogDialog", null);
}

async function onLogout() {
  open.value = false;
  try {
    const { data } = await identityApi.logout();
    // The socket keeps the rooms it joined as this user until it reconnects.
    socket.disconnect();
    const oidcLogoutUrl = (data as { oidc_logout_url?: string })
      ?.oidc_logout_url;
    if (oidcLogoutUrl) {
      window.location.href = oidcLogoutUrl;
      return;
    }
    await refetchCSRFToken();
    snackbar.success(t("common.logout-success"), { icon: "mdi-check-bold" });
    await router.push({ name: ROUTES.LOGIN });
    const pinia = getActivePinia() as
      { _s?: Map<string, { reset?: () => void } & StateTree> } | undefined;
    pinia?._s?.forEach((store) => {
      store.reset?.();
    });
  } catch (error) {
    snackbar.error(t("common.logout-error"), {
      icon: "mdi-close-circle",
    });
    console.error("Logout error:", error);
  }
}
</script>

<template>
  <RMenu
    v-model="open"
    location="bottom end"
    :offset="8"
    width="260px"
    max-height="calc(100dvh - var(--r-nav-h) - 24px)"
    sheet-on-mobile
    sheet-full-height
  >
    <template #activator="{ props: menuProps }">
      <RButton
        v-bind="menuProps"
        variant="text"
        class="r-user"
        data-user-menu-trigger
        :aria-label="`Account menu for ${user?.username ?? 'Guest'}`"
      >
        <RBadge
          :model-value="unreadCount > 0"
          :content="unreadCount"
          bordered
          :inset="4"
        >
          <RAvatar :image="avatarSrc" size="30" />
        </RBadge>
        <span class="r-user__name">
          {{ user?.username ?? "Guest" }}
        </span>
        <RIcon
          icon="mdi-chevron-down"
          size="16"
          class="r-user__chevron r-chevron-toggle"
        />
      </RButton>
    </template>

    <!-- User header, inlined. The layout is feature-specific so it
         lives at the call site, not in the lib. -->
    <div class="r-user-menu__header">
      <RAvatar :image="avatarSrc" size="30" />
      <div class="r-user-menu__header-text">
        <div class="r-user-menu__header-title">
          {{ user?.username ?? "Guest" }}
        </div>
        <div v-if="user?.role" class="r-user-menu__header-sub">
          {{ user.role }}
        </div>
      </div>
    </div>

    <RDivider />

    <!-- Account -->
    <div class="r-user-menu__group">
      <div class="r-user-menu__group-label">
        {{ t("settings.group-account") }}
      </div>
      <RMenuItem
        v-if="canSeeProfile"
        :to="{ name: ROUTES.USER_PROFILE, params: { user: user?.id } }"
        icon="mdi-account-outline"
        :label="t('common.profile')"
        @click="open = false"
      />
      <RMenuItem
        :to="{ name: ROUTES.USER_INTERFACE }"
        icon="mdi-palette-outline"
        :label="t('common.user-interface')"
        @click="open = false"
      />
      <RMenuItem
        :to="{ name: ROUTES.NOTIFICATIONS }"
        icon="mdi-bell-outline"
        :label="t('notifications.notifications')"
        @click="open = false"
      >
        <template #append>
          <RBadge
            inline
            :model-value="unreadCount > 0"
            :content="unreadCount"
          />
        </template>
      </RMenuItem>
      <RMenuItem
        v-if="canSeeDesktopEmulators"
        :to="{ name: ROUTES.DESKTOP_EMULATORS }"
        icon="mdi-controller"
        :label="t('settings.desktop-emulators')"
        @click="open = false"
      />
    </div>

    <!-- Library -->
    <div class="r-user-menu__group">
      <div class="r-user-menu__group-label">
        {{ t("settings.group-library") }}
      </div>
      <RMenuItem
        v-if="canScan"
        :to="{ name: ROUTES.SCAN }"
        icon="mdi-radar"
        :label="t('scan.scan')"
        @click="open = false"
      />
      <RMenuItem
        v-if="canUpload"
        :to="{ name: ROUTES.UPLOAD }"
        icon="mdi-cloud-upload-outline"
        :label="t('common.upload-roms')"
        @click="open = false"
      />
      <RMenuItem
        v-if="canSeeLibraryMgmt"
        :to="{ name: ROUTES.LIBRARY_MANAGEMENT }"
        icon="mdi-table-cog"
        :label="t('common.library-management')"
        @click="open = false"
      />
      <RMenuItem
        v-if="canSeeScanSettings"
        :to="{ name: ROUTES.SCAN_SETTINGS }"
        icon="mdi-magnify-scan"
        :label="t('settings.scan-settings')"
        @click="open = false"
      />
      <RMenuItem
        v-if="canSeeConversionSettings"
        :to="{ name: ROUTES.CONVERSION_SETTINGS }"
        icon="mdi-swap-horizontal"
        :label="t('settings.conversion-settings')"
        @click="open = false"
      />
      <RMenuItem
        v-if="isAdmin"
        :to="{ name: ROUTES.METADATA_SOURCES }"
        icon="mdi-database-cog-outline"
        :label="t('scan.metadata-sources')"
        @click="open = false"
      />
      <RMenuItem
        v-if="canSeeApiTokens"
        :to="{ name: ROUTES.CLIENT_API_TOKENS }"
        icon="mdi-key-variant"
        :label="t('settings.client-api-tokens')"
        @click="open = false"
      />
      <RMenuItem
        v-if="canSeeDevices"
        :to="{ name: ROUTES.DEVICES }"
        icon="mdi-devices"
        :label="t('settings.devices')"
        @click="open = false"
      />
    </div>

    <!-- System -->
    <div class="r-user-menu__group">
      <div class="r-user-menu__group-label">
        {{ t("settings.group-system") }}
      </div>
      <RMenuItem
        v-if="canSeeAdmin"
        :to="{ name: ROUTES.ADMINISTRATION }"
        icon="mdi-shield-account-outline"
        :label="t('common.administration')"
        @click="open = false"
      />
      <RMenuItem
        :to="{ name: ROUTES.ACTIVITY }"
        icon="mdi-access-point"
        :label="t('activity.active-sessions')"
        @click="open = false"
      />
      <RMenuItem
        v-if="isAdmin"
        :to="{ name: ROUTES.SERVER_STATS }"
        icon="mdi-server"
        :label="t('common.server-stats')"
        @click="open = false"
      />
      <RMenuItem
        v-if="isAdmin"
        :to="{ name: ROUTES.LOGS }"
        icon="mdi-text-box-search-outline"
        :label="t('common.logs')"
        @click="open = false"
      />
    </div>

    <!-- Tools -->
    <div class="r-user-menu__group">
      <div class="r-user-menu__group-label">
        {{ t("settings.group-tools") }}
      </div>
      <RMenuItem
        :to="{ name: ROUTES.MUSIC }"
        icon="mdi-music-box-multiple-outline"
        :label="t('common.jukebox')"
        @click="open = false"
      >
        <template #append>
          <RChip size="x-small" color="primary">
            {{ t("common.beta") }}
          </RChip>
        </template>
      </RMenuItem>
      <RMenuItem
        :to="{ name: ROUTES.CONTROLLER_DEBUG }"
        icon="mdi-controller"
        :label="t('settings.controller-debug')"
        @click="open = false"
      >
        <template #append>
          <RChip size="x-small" color="primary">
            {{ t("common.beta") }}
          </RChip>
        </template>
      </RMenuItem>
    </div>

    <RDivider />

    <!-- About is visible to everyone; Changelog is gated to editor+ (it
           surfaces librarian-oriented release notes). Both remain dialogs
           (no dedicated views). -->
    <RMenuItem
      icon="mdi-help-circle-outline"
      :label="t('common.about')"
      @click="showAbout"
    />
    <RMenuItem
      v-if="canSeeChangelog"
      icon="mdi-clock-outline"
      :label="t('common.changelog')"
      @click="showChangelog"
    />

    <RDivider />

    <RMenuItem
      icon="mdi-logout"
      variant="danger"
      :label="t('common.logout')"
      @click="onLogout"
    />
  </RMenu>
</template>

<style scoped>
.r-user {
  background: var(--r-color-surface) !important;
  border: 1px solid var(--r-color-border-strong) !important;
  border-radius: var(--r-radius-pill) !important;
  padding: 3px 12px 3px 3px !important;
  color: var(--r-color-fg) !important;
  height: var(--r-nav-pill-h) !important;
  min-width: 0 !important;
  opacity: 1;
  transition: background var(--r-motion-fast) var(--r-motion-ease-out);
}

.r-user:hover {
  background: var(--r-color-surface-hover) !important;
}

.r-user__chevron {
  color: var(--r-color-fg-muted);
}

.r-user__name {
  font-size: 13px;
  font-weight: var(--r-font-weight-medium);
}

/* Phones keep the trigger to the avatar so the top bar always has the same
   room for the scan indicator and the mini player. */
html[data-bp~="xs"] .r-user {
  padding: 3px !important;
}
html[data-bp~="xs"] .r-user__name,
html[data-bp~="xs"] .r-user__chevron {
  display: none;
}

/* Group section inside the dropdown: a small uppercase label above each
   cluster so the IA mirrors SettingsSidebar exactly. The label is omitted
   for the trailing Actions/About/Logout regions where dividers already
   communicate the boundary. */
.r-user-menu__group {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 4px 0 6px;
}

.r-user-menu__group-label {
  text-transform: uppercase;
  letter-spacing: 0.08em;
  font-size: 10px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg-muted);
  padding: 4px 12px 2px;
}

/* Inlined header. Identity card at the top
   of the dropdown: avatar + username + role pill. */
.r-user-menu__header {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 10px 12px;
  min-width: 0;
}
.r-user-menu__header-text {
  min-width: 0;
}
.r-user-menu__header-title {
  font-size: 13px;
  font-weight: var(--r-font-weight-bold);
  color: var(--r-color-fg);
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.r-user-menu__header-sub {
  font-size: 10.5px;
  font-weight: var(--r-font-weight-semibold);
  text-transform: capitalize;
  color: var(--r-color-fg-muted);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
