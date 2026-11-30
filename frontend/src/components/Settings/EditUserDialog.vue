<script setup lang="ts">
// EditUserDialog: edit a user's profile AND access in one place. Profile
// fields (username/password/email/avatar) plus an Access section that replaces
// the old role picker: an Admin toggle, and for non-admins the permission
// group and the platforms hidden from them. Emitter-driven
// (`showEditUserDialog`).
import { useObjectUrl } from "@vueuse/core";
import type { Emitter } from "mitt";
import { computed, inject, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { OverrideSchemaIO, PermAction, PermEntity } from "@/__generated__";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RIcon, RSelect, RSpinner, RSwitch, RTextField } from "@/lib";
import RDialog from "@/lib/overlays/RDialog/RDialog.vue";
import permissionsApi from "@/services/api/permissions";
import platformApi from "@/services/api/platform";
import userApi from "@/services/api/user";
import storeAuth from "@/stores/auth";
import storeHeartbeat from "@/stores/heartbeat";
import storePermissionGroups from "@/stores/permissionGroups";
import type { Platform } from "@/stores/platforms";
import storeUsers from "@/stores/users";
import type { Events } from "@/types/emitter";
import type { UserItem } from "@/types/user";
import { needsCurrentPassword } from "@/utils/currentPassword";
import { userAvatarUrl } from "@/utils/userAvatar";
import AgeLimitFields from "./AgeLimitFields.vue";
import HiddenGamesPicker from "./HiddenGamesPicker.vue";
import HiddenPlatformsPicker from "./HiddenPlatformsPicker.vue";
import OverridesMatrix from "./OverridesMatrix.vue";
import { createAgeSettingsDraft } from "./ageSettingsDraft";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const auth = storeAuth();
const heartbeat = storeHeartbeat();
const usersStore = storeUsers();
const groupsStore = storePermissionGroups();
const emitter = inject<Emitter<Events>>("emitter");
const snackbar = useSnackbar();

const show = ref(false);
const submitting = ref(false);
const user = ref<UserItem | null>(null);
const confirmPassword = ref("");
const currentPassword = ref("");
const savedEmail = ref<string | null>(null);
const confirmEmail = ref(false);
const imagePreviewUrl = useObjectUrl(() => user.value?.avatar);
const fileInputRef = ref<HTMLInputElement | null>(null);

// Access section.
const isAdmin = ref(false);
const platforms = ref<Platform[]>([]);
const groupId = ref<number | null>(null);
const originalGroupId = ref<number | null>(null);
const hiddenPlatformIds = ref<number[]>([]);
const originalHiddenPlatformIds = ref<number[]>([]);

// The user's own age settings; null keeps the group's.
const {
  draft: age,
  load: loadAge,
  changed: ageSettingsChanged,
} = createAgeSettingsDraft();
// The access fields show, and save, only once this user's access has loaded.
const accessLoaded = ref(false);
const accessError = ref(false);

// Advanced: per-user overrides + per-game hiding.
const showAdvanced = ref(false);
const entities = ref<PermEntity[]>([]);
const ownableEntities = ref<PermEntity[]>([]);
const actions = ref<PermAction[]>([]);
const overrides = ref<OverrideSchemaIO[]>([]);
const originalOverrides = ref<OverrideSchemaIO[]>([]);
const hiddenRomIds = ref<number[]>([]);
const originalHiddenRomIds = ref<number[]>([]);

function overridesKey(list: OverrideSchemaIO[]): string {
  return JSON.stringify(
    [...list].sort((a, b) =>
      `${a.entity}.${a.action}`.localeCompare(`${b.entity}.${b.action}`),
    ),
  );
}

async function ensureCatalog() {
  if (entities.value.length) return;
  try {
    const { data } = await permissionsApi.fetchCatalog();
    entities.value = data.entities;
    ownableEntities.value = data.ownable_entities;
    actions.value = data.actions;
  } catch (err) {
    console.error("Failed to load permission catalog", err);
  }
}

const editingSelf = computed(() => user.value?.id === auth.user?.id);

const emailLocked = computed(
  () => editingSelf.value && !!auth.user?.email_managed_by_oidc,
);

// A first OIDC sign-in links an account by email only once an admin confirms
// it. A changed email is trusted on save, so the switch covers the saved one.
const canConfirmEmail = computed(
  () =>
    heartbeat.value.OIDC.ENABLED &&
    auth.user?.role === "admin" &&
    !!user.value &&
    !user.value.email_trusted &&
    !!savedEmail.value &&
    (user.value.email ?? "").toLowerCase() === savedEmail.value.toLowerCase(),
);

const requiresCurrentPassword = computed(
  () =>
    editingSelf.value &&
    !!auth.user &&
    !!user.value &&
    needsCurrentPassword(auth.user, user.value),
);

const inheritedAgeSettings = computed(() => {
  const group = groupsStore.groups.find((g) => g.id === groupId.value);
  return {
    ageLimit: group?.age_limit ?? null,
    hideUnrated: group?.hide_unrated_roms ?? false,
  };
});

const groupItems = computed(() =>
  groupsStore.groups.map((g) => ({ title: g.name, value: g.id })),
);

const sortedPlatforms = computed(() =>
  [...platforms.value].sort((a, b) =>
    a.display_name.localeCompare(b.display_name),
  ),
);

let openToken = 0;

async function open(toEdit: Events["showEditUserDialog"]) {
  const token = ++openToken;
  user.value = { ...toEdit, password: "", avatar: undefined };
  confirmPassword.value = "";
  currentPassword.value = "";
  savedEmail.value = toEdit.email;
  confirmEmail.value = false;
  isAdmin.value = toEdit.role === "admin";
  showAdvanced.value = false;
  accessLoaded.value = false;
  accessError.value = false;
  loadAge();
  show.value = true;

  try {
    const [perms, , platformsResp] = await Promise.all([
      permissionsApi.fetchUserPermissions(toEdit.id),
      groupsStore.ensureLoaded(),
      platforms.value.length
        ? Promise.resolve(null)
        : platformApi.getPlatforms(),
      ensureCatalog(),
    ]);
    // A slower response for a user opened earlier must not land on this one.
    if (token !== openToken) return;
    if (platformsResp) platforms.value = platformsResp.data;
    // A null group means the user follows the server default group; show it
    // as selected so the picker never displays a meaningless empty option.
    const defaultGroupId = groupsStore.defaultGroup?.id ?? null;
    groupId.value = perms.data.permission_group_id ?? defaultGroupId;
    originalGroupId.value = groupId.value;

    const hiddenPlatforms = perms.data.hidden
      .filter((h) => h.entity === "platforms")
      .map((h) => h.entity_id);
    hiddenPlatformIds.value = [...hiddenPlatforms];
    originalHiddenPlatformIds.value = [...hiddenPlatforms];

    const hiddenRoms = perms.data.hidden
      .filter((h) => h.entity === "roms")
      .map((h) => h.entity_id);
    hiddenRomIds.value = [...hiddenRoms];
    originalHiddenRomIds.value = [...hiddenRoms];

    loadAge({
      ageLimit: perms.data.age_limit ?? null,
      hideUnrated: perms.data.hide_unrated_roms ?? null,
    });

    overrides.value = perms.data.overrides.map((o) => ({ ...o }));
    originalOverrides.value = perms.data.overrides.map((o) => ({ ...o }));
    accessLoaded.value = true;
  } catch (err) {
    if (token !== openToken) return;
    accessError.value = true;
    console.error("Failed to load user permissions", err);
  }
}

useEmitterEvent("showEditUserDialog", (toEdit) => void open(toEdit));

const avatarSrc = computed(() => {
  if (imagePreviewUrl.value) return imagePreviewUrl.value;
  return userAvatarUrl({
    userId: user.value?.id,
    avatarPath: user.value?.avatar_path,
    updatedAt: user.value?.updated_at,
  });
});

const confirmPasswordRules = computed(() => [
  (v: string) =>
    !user.value?.password || !!v || t("settings.repeat-password-required"),
  (v: string) =>
    v === (user.value?.password ?? "") || t("settings.passwords-must-match"),
]);

const passwordChangeValid = computed(() => {
  const pw = user.value?.password ?? "";
  if (!pw) return true;
  return pw.length >= 6 && pw === confirmPassword.value;
});

function triggerFileInput() {
  fileInputRef.value?.click();
}

function previewImage(event: Event) {
  const input = event.target as HTMLInputElement;
  if (!input.files || !input.files[0] || !user.value) return;
  user.value.avatar = input.files[0];
}

function diffHidden(
  entity: PermEntity,
  current: number[],
  original: number[],
  userId: number,
): Promise<unknown>[] {
  const added = current.filter((id) => !original.includes(id));
  const removed = original.filter((id) => !current.includes(id));
  return [
    ...added.map((id) =>
      permissionsApi.addHiddenEntity({
        entity,
        entity_id: id,
        user_id: userId,
      }),
    ),
    ...removed.map((id) =>
      permissionsApi.removeHiddenEntity({
        entity,
        entity_id: id,
        user_id: userId,
      }),
    ),
  ];
}

// The access edits to save, read up front: opening another user while a save
// is in flight replaces every access ref.
function accessEdits(userId: number) {
  const groupChanged = groupId.value !== originalGroupId.value;
  const overridesChanged =
    overridesKey(overrides.value) !== overridesKey(originalOverrides.value);
  const ageChanged = ageSettingsChanged();
  const changed = groupChanged || overridesChanged || ageChanged;
  const hidden = {
    platforms: [...hiddenPlatformIds.value],
    originalPlatforms: [...originalHiddenPlatformIds.value],
    roms: [...hiddenRomIds.value],
    originalRoms: [...originalHiddenRomIds.value],
  };
  return {
    groupId: groupChanged ? groupId.value : undefined,
    permissions: changed
      ? {
          set_group: groupChanged,
          permission_group_id: groupId.value,
          overrides: overridesChanged ? [...overrides.value] : null,
          set_age_settings: ageChanged,
          age_limit: age.value.ageLimit,
          hide_unrated_roms: age.value.hideUnrated,
        }
      : null,
    saveHidden: () =>
      Promise.all([
        ...diffHidden(
          "platforms",
          hidden.platforms,
          hidden.originalPlatforms,
          userId,
        ),
        ...diffHidden("roms", hidden.roms, hidden.originalRoms, userId),
      ]),
  };
}

async function save() {
  if (!user.value || submitting.value) return;
  submitting.value = true;
  const token = openToken;
  const userId = user.value.id;
  // Group, overrides and hidden entities apply to non-admins (admins bypass).
  const access =
    !isAdmin.value && accessLoaded.value ? accessEdits(userId) : null;
  try {
    // Role is derived from the Admin toggle (admin vs plain user). Self-role
    // changes are ignored by the backend, so leave it untouched when editing
    // yourself.
    if (!editingSelf.value) {
      user.value.role = isAdmin.value ? "admin" : "user";
    }
    const { data } = await userApi.updateUser({
      ...user.value,
      current_password: requiresCurrentPassword.value
        ? currentPassword.value
        : undefined,
      confirm_email:
        confirmEmail.value && canConfirmEmail.value
          ? (savedEmail.value ?? undefined)
          : undefined,
    });

    let nextUser = data;
    if (access) {
      if (access.permissions) {
        await permissionsApi.updateUserPermissions(userId, access.permissions);
      }
      if (access.groupId !== undefined) {
        nextUser = { ...data, permission_group_id: access.groupId };
      }
      await access.saveHidden();
    }

    snackbar.success(t("settings.user-updated", { username: data.username }), {
      icon: "mdi-check-bold",
    });
    usersStore.update(nextUser);
    if (data.id === auth.user?.id) auth.setCurrentUser(data);
    emitter?.emit("refreshDrawer", null);
    // A dialog reopened mid-save stays open, locked until this save settles.
    if (token === openToken) show.value = false;
  } catch (err) {
    const e = err as {
      response?: { data?: { detail?: string }; statusText?: string };
      message?: string;
    };
    snackbar.error(
      t("settings.unable-to-edit-user", {
        detail:
          e?.response?.data?.detail || e?.response?.statusText || e?.message,
      }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    submitting.value = false;
  }
}

function close() {
  show.value = false;
}
</script>

<template>
  <RDialog
    v-if="user"
    v-model="show"
    icon="mdi-account-edit"
    :width="640"
    scroll-content
    cancelable
    @close="close"
  >
    <template #header>
      <span class="r-user-dialog__title">{{ t("settings.edit-user") }}</span>
    </template>
    <template #content>
      <!-- Edits made mid-save would be lost, since save() reads them up front. -->
      <div class="r-user-dialog__edit-grid" :inert="submitting">
        <div class="r-user-dialog__form">
          <RTextField
            v-model="user.username"
            prefix-label="stacked"
            :rules="usersStore.usernameRules"
            required
            clearable
          >
            <template #prefix-label>
              <RIcon icon="mdi-account-outline" size="14" />
              {{ t("settings.username") }}
            </template>
          </RTextField>
          <RTextField
            v-model="user.password"
            prefix-label="stacked"
            :placeholder="t('settings.password-placeholder')"
            type="password"
            autocomplete="new-password"
            clearable
          >
            <template #prefix-label>
              <RIcon icon="mdi-key-outline" size="14" />
              {{ t("settings.password") }}
            </template>
          </RTextField>
          <RTextField
            v-if="user.password"
            v-model="confirmPassword"
            prefix-label="stacked"
            :rules="confirmPasswordRules"
            type="password"
            autocomplete="new-password"
            required
            clearable
          >
            <template #prefix-label>
              <RIcon icon="mdi-key-variant" size="14" />
              {{ t("settings.repeat-password") }}
            </template>
          </RTextField>
          <RTextField
            v-model="user.email"
            prefix-label="stacked"
            :rules="usersStore.emailRules"
            type="email"
            :readonly="emailLocked"
            :hint="
              emailLocked ? t('settings.email-managed-by-oidc') : undefined
            "
            required
            clearable
          >
            <template #prefix-label>
              <RIcon icon="mdi-email-outline" size="14" />
              {{ t("settings.email") }}
            </template>
          </RTextField>
          <div v-if="canConfirmEmail" class="r-user-dialog__confirm-email">
            <RSwitch
              v-model="confirmEmail"
              :label="t('settings.confirm-email')"
            />
            <span class="r-user-dialog__hint">
              {{ t("settings.confirm-email-hint") }}
            </span>
          </div>
          <RTextField
            v-if="requiresCurrentPassword"
            v-model="currentPassword"
            prefix-label="stacked"
            :hint="t('settings.current-password-hint')"
            type="password"
            autocomplete="current-password"
            required
            clearable
          >
            <template #prefix-label>
              <RIcon icon="mdi-lock-outline" size="14" />
              {{ t("settings.current-password") }}
            </template>
          </RTextField>
        </div>
        <!-- Avatar is an image-upload control, not a text/icon button: it keeps
             a native <button> (matches v2's raw-<img> avatar convention). -->
        <button
          type="button"
          class="r-user-dialog__avatar"
          :aria-label="t('settings.change-avatar')"
          @click="triggerFileInput"
        >
          <img :src="avatarSrc" :alt="user.username" />
          <span class="r-user-dialog__avatar-edit">
            <RIcon icon="mdi-pencil" size="20" />
          </span>
        </button>
        <input
          ref="fileInputRef"
          type="file"
          accept="image/*"
          class="r-user-dialog__file"
          :aria-label="t('settings.change-avatar')"
          @change="previewImage"
        />
      </div>

      <div class="r-user-dialog__access" :inert="submitting">
        <span class="r-user-dialog__access-label">
          <RIcon icon="mdi-shield-account-outline" size="14" />
          {{ t("settings.access") }}
        </span>

        <div class="r-user-dialog__admin">
          <RSwitch
            v-model="isAdmin"
            :disabled="editingSelf"
            :label="t('settings.administrator')"
          />
          <span class="r-user-dialog__hint">
            {{
              editingSelf
                ? t("settings.cannot-change-own-role")
                : t("settings.administrator-hint")
            }}
          </span>
        </div>

        <p v-if="!isAdmin && accessError" class="r-user-dialog__hint">
          {{ t("settings.access-load-error") }}
        </p>
        <div
          v-else-if="!isAdmin && !accessLoaded"
          class="r-user-dialog__access-loading"
        >
          <RSpinner :size="20" :aria-label="t('common.loading')" />
        </div>
        <template v-else-if="!isAdmin">
          <RSelect
            v-model="groupId"
            variant="outlined"
            :items="groupItems"
            item-title="title"
            item-value="value"
            prefix-label="stacked"
            :hint="t('settings.permission-group-hint')"
          >
            <template #prefix-label>
              <RIcon icon="mdi-account-group-outline" size="14" />
              {{ t("settings.permission-group") }}
            </template>
          </RSelect>
          <HiddenPlatformsPicker
            v-model="hiddenPlatformIds"
            :platforms="sortedPlatforms"
            :hint="t('settings.hidden-platforms-hint')"
          >
            <template #prefix-label>
              <RIcon icon="mdi-controller" size="14" />
              {{ t("settings.hidden-platforms") }}
            </template>
          </HiddenPlatformsPicker>
          <AgeLimitFields
            v-model:age-limit="age.ageLimit"
            v-model:hide-unrated="age.hideUnrated"
            :inherited="inheritedAgeSettings"
          />

          <RButton
            block
            variant="text"
            size="small"
            :prepend-icon="
              showAdvanced ? 'mdi-chevron-down' : 'mdi-chevron-right'
            "
            :aria-expanded="showAdvanced"
            class="r-user-dialog__advanced-toggle"
            @click="showAdvanced = !showAdvanced"
          >
            {{ t("settings.advanced-permissions") }}
          </RButton>

          <template v-if="showAdvanced">
            <div class="r-user-dialog__field">
              <span class="r-user-dialog__field-label">
                {{ t("settings.permission-overrides") }}
              </span>
              <span class="r-user-dialog__hint">
                {{ t("settings.permission-overrides-hint") }}
              </span>
              <OverridesMatrix
                v-model="overrides"
                :entities="entities"
                :ownable-entities="ownableEntities"
                :actions="actions"
              />
            </div>
            <div class="r-user-dialog__field">
              <span class="r-user-dialog__field-label">
                {{ t("settings.hidden-games") }}
              </span>
              <HiddenGamesPicker v-model="hiddenRomIds" />
            </div>
          </template>
        </template>
      </div>
    </template>
    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        :loading="submitting"
        :disabled="
          !user.username ||
          !passwordChangeValid ||
          (requiresCurrentPassword && !currentPassword)
        "
        @click="save"
      >
        {{ t("common.apply") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-user-dialog__title {
  font-weight: var(--r-font-weight-semibold);
}
.r-user-dialog__edit-grid {
  display: grid;
  grid-template-columns: 1fr 160px;
  gap: 24px;
  align-items: start;
}
html[data-bp~="xs"] .r-user-dialog__edit-grid {
  grid-template-columns: 1fr;
}
.r-user-dialog__form {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.r-user-dialog__avatar {
  position: relative;
  appearance: none;
  border: 0;
  padding: 0;
  background: transparent;
  cursor: pointer;
  border-radius: 50%;
  overflow: hidden;
  width: 140px;
  height: 140px;
  flex-shrink: 0;
  justify-self: center;
}
.r-user-dialog__avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.r-user-dialog__avatar-edit {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: color-mix(in srgb, black 50%, transparent);
  color: var(--r-color-overlay-fg);
  opacity: 0;
  transition: opacity var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-user-dialog__avatar:hover .r-user-dialog__avatar-edit,
.r-user-dialog__avatar:focus-visible .r-user-dialog__avatar-edit {
  opacity: 1;
}
.r-user-dialog__file {
  position: absolute;
  width: 0;
  height: 0;
  opacity: 0;
  pointer-events: none;
}

.r-user-dialog__access {
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin-top: 20px;
  padding-top: 20px;
  border-top: 1px solid var(--r-color-border);
}
.r-user-dialog__access-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--r-color-fg-secondary);
}
.r-user-dialog__admin {
  display: flex;
  align-items: baseline;
  gap: 12px;
  flex-wrap: wrap;
}
.r-user-dialog__confirm-email {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.r-user-dialog__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.r-user-dialog__field-label {
  font-size: 12px;
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg-secondary);
}
.r-user-dialog__hint {
  font-size: 12px;
  color: var(--r-color-fg-muted);
}
.r-user-dialog__access-loading {
  display: flex;
  justify-content: center;
  padding: 16px;
}
.r-user-dialog__advanced-toggle {
  align-self: flex-start;
}
</style>
