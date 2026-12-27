<script setup lang="ts">
// NotificationChannelsSection: the user's channels (Apprise services, webhooks
// and email addresses), each forwarding the notifications its filters let through.
import { onMounted, reactive, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { NotificationChannelSchema } from "@/__generated__";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import { useConfirm } from "@/app/composables/useConfirm";
import { useGridNav } from "@/app/composables/useGridNav";
import { useSnackbar } from "@/app/composables/useSnackbar";
import notificationChannelApi from "@/app/islands/notification_channels/api";
import NotificationChannelDialog from "@/app/islands/notification_channels/components/NotificationChannelDialog.vue";
import {
  CHANNEL_ICONS,
  NOTIFICATION_CHANNEL_CODE_MAX_LENGTH,
} from "@/app/islands/notification_channels/utils";
import { formatRelativeDate } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import {
  RAvatar,
  RButton,
  REmptyState,
  RIcon,
  RSkeletonBlock,
  RSwitch,
  RTag,
  RTextField,
} from "@/lib";
import { useIsAlive } from "@/lib/composables/useIsAlive";

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const isAlive = useIsAlive();

const channels = ref<NotificationChannelSchema[]>([]);
const loaded = ref(false);
const dialogOpen = ref(false);
const editing = ref<NotificationChannelSchema | null>(null);
const busy = reactive(new Set<number>());
const deleting = reactive(new Set<number>());
const codes = reactive<Record<number, string>>({});

const listRoot = ref<HTMLElement | null>(null);
useGridNav(listRoot, {
  rowSelector: ".r-channel",
  getCells: (row) =>
    Array.from(
      row.querySelectorAll<HTMLElement>(
        "button:not([disabled]), input:not([disabled])",
      ),
    ),
});

// Counts the changes made here, so a reload that raced one doesn't undo it.
let localChanges = 0;

function setChannels(next: NotificationChannelSchema[]) {
  channels.value = next;
  localChanges++;
}

async function load() {
  const changesBefore = localChanges;
  try {
    const { data } = await notificationChannelApi.getChannels();
    if (isAlive.value && localChanges === changesBefore) channels.value = data;
  } catch (error) {
    console.error("Could not load notification channels:", error);
    snackbar.error(t("notifications.channels-load-failed"));
  } finally {
    loaded.value = true;
  }
}

onMounted(load);

function patch(id: number, fields: Partial<NotificationChannelSchema>) {
  setChannels(
    channels.value.map((c) => (c.id === id ? { ...c, ...fields } : c)),
  );
}

function replace(channel: NotificationChannelSchema) {
  patch(channel.id, channel);
}

function openDialog(channel: NotificationChannelSchema | null) {
  editing.value = channel;
  dialogOpen.value = true;
}

function notifyCodeSent(channel: NotificationChannelSchema) {
  snackbar.info(
    t("notifications.channel-code-sent", { address: channel.target }),
    { icon: "mdi-email-fast-outline" },
  );
}

function onSaved(channel: NotificationChannelSchema) {
  const before = channels.value.find((c) => c.id === channel.id);
  if (before) {
    replace(channel);
  } else {
    setChannels([...channels.value, channel]);
  }
  // A code only goes out for an address that's new to the channel.
  if (!channel.confirmed && before?.target !== channel.target) {
    notifyCodeSent(channel);
  } else {
    snackbar.success(t("notifications.channel-saved"));
  }
}

function filtersLabel(channel: NotificationChannelSchema): string {
  const level = t(`notifications.channel-level-${channel.min_level}`);
  const topics = channel.topics
    ? channel.topics
        .map((topic) => t(`notifications.topic-${topic}`))
        .join(", ")
    : t("notifications.channel-topics-all");
  return `${level} · ${topics}`;
}

// Optimistic: the switch flips at once and flips back if the server refuses.
async function toggle(channel: NotificationChannelSchema, enabled: boolean) {
  patch(channel.id, { enabled });
  try {
    const { data } = await notificationChannelApi.update(channel.id, {
      enabled,
    });
    replace(data);
  } catch (error) {
    console.error("Could not update notification channel:", error);
    patch(channel.id, { enabled: !enabled });
    snackbar.error(t("notifications.channel-update-failed"));
  }
}

async function sendTest(channel: NotificationChannelSchema) {
  busy.add(channel.id);
  try {
    const { data } = await notificationChannelApi.test(channel.id);
    if (data.ok) {
      snackbar.success(t("notifications.channel-test-ok"));
    } else {
      snackbar.error(
        t("notifications.channel-test-failed", { error: data.error ?? "" }),
      );
    }
    await load();
  } catch (error) {
    console.error("Could not test notification channel:", error);
    snackbar.error(
      errorMessage(
        error,
        t("notifications.channel-test-failed", { error: "" }),
      ),
    );
  } finally {
    busy.delete(channel.id);
  }
}

async function confirmCode(channel: NotificationChannelSchema) {
  const code = (codes[channel.id] ?? "").trim();
  if (!code) return;
  busy.add(channel.id);
  try {
    const { data } = await notificationChannelApi.confirm(channel.id, code);
    replace(data);
    delete codes[channel.id];
    snackbar.success(t("notifications.channel-confirmed"));
  } catch (error) {
    console.error("Could not confirm notification channel:", error);
    snackbar.error(
      errorMessage(error, t("notifications.channel-confirm-failed")),
    );
  } finally {
    busy.delete(channel.id);
  }
}

async function resendCode(channel: NotificationChannelSchema) {
  try {
    await notificationChannelApi.resendCode(channel.id);
    notifyCodeSent(channel);
  } catch (error) {
    console.error("Could not resend the confirmation code:", error);
    snackbar.error(
      errorMessage(error, t("notifications.channel-resend-failed")),
    );
  }
}

async function remove(channel: NotificationChannelSchema) {
  if (deleting.has(channel.id)) return;
  const ok = await confirm({
    title: t("notifications.channel-delete-title", { name: channel.name }),
    body: t("notifications.channel-delete-body"),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!ok) return;
  deleting.add(channel.id);
  try {
    await notificationChannelApi.remove(channel.id);
    setChannels(channels.value.filter((c) => c.id !== channel.id));
  } catch (error) {
    console.error("Could not delete notification channel:", error);
    snackbar.error(t("notifications.channel-delete-failed"));
  } finally {
    deleting.delete(channel.id);
  }
}
</script>

<template>
  <div class="r-channels">
    <div v-if="!loaded" class="r-channels__list">
      <RSkeletonBlock
        v-for="n in 2"
        :key="`sk-${n}`"
        width="100%"
        height="72px"
        rounded="lg"
      />
    </div>

    <REmptyState
      v-else-if="channels.length === 0"
      icon="mdi-send-variant-outline"
      :title="t('notifications.channels-empty')"
      :hint="t('notifications.channels-empty-hint')"
    >
      <template #corner>
        <DocsLink
          docs="notification-channels"
          :topic="t('notifications.channels')"
        />
      </template>
    </REmptyState>

    <ul v-else ref="listRoot" class="r-channels__list">
      <li
        v-for="channel in channels"
        :key="channel.id"
        class="r-channel"
        :class="{ 'r-channel--off': !channel.enabled }"
      >
        <div class="r-channel__main">
          <RAvatar
            :icon="CHANNEL_ICONS[channel.type]"
            variant="translucent"
            size="36"
            class="r-channel__icon"
          />
          <span class="r-channel__text">
            <span class="r-channel__heading">
              <span class="r-channel__name">{{ channel.name }}</span>
              <RTag
                v-if="channel.service_name"
                size="x-small"
                :text="channel.service_name"
              />
            </span>
            <span class="r-channel__target">{{ channel.target }}</span>
            <span class="r-channel__meta">
              {{ filtersLabel(channel) }}
            </span>
            <span
              v-if="channel.last_error"
              class="r-channel__meta r-channel__meta--error"
            >
              <RIcon icon="mdi-alert-circle-outline" size="14" />
              {{
                t("notifications.channel-last-error", {
                  error: channel.last_error,
                })
              }}
            </span>
            <span v-else-if="channel.last_delivered_at" class="r-channel__meta">
              {{
                t("notifications.channel-last-sent", {
                  when: formatRelativeDate(channel.last_delivered_at),
                })
              }}
            </span>
          </span>
          <span class="r-channel__actions">
            <RSwitch
              :model-value="channel.enabled"
              :disabled="!channel.confirmed"
              :aria-label="t('notifications.channel-enabled')"
              @update:model-value="toggle(channel, $event)"
            />
            <RButton
              variant="text"
              size="small"
              icon="mdi-send-check-outline"
              :loading="busy.has(channel.id)"
              :disabled="!channel.confirmed"
              :aria-label="t('notifications.channel-test')"
              @click="sendTest(channel)"
            />
            <RButton
              variant="text"
              size="small"
              icon="mdi-pencil-outline"
              :aria-label="t('notifications.channel-edit')"
              @click="openDialog(channel)"
            />
            <RButton
              variant="text"
              size="small"
              icon="mdi-delete-outline"
              color="danger"
              :loading="deleting.has(channel.id)"
              :disabled="deleting.has(channel.id)"
              :aria-label="t('notifications.channel-delete')"
              @click="remove(channel)"
            />
          </span>
        </div>

        <div v-if="!channel.confirmed" class="r-channel__confirm">
          <span class="r-channel__meta">
            {{ t("notifications.channel-awaiting-code") }}
          </span>
          <div class="r-channel__code">
            <RTextField
              v-model="codes[channel.id]"
              class="r-channel__code-input"
              :placeholder="t('notifications.channel-code')"
              :aria-label="t('notifications.channel-code')"
              inputmode="numeric"
              autocomplete="one-time-code"
              :maxlength="NOTIFICATION_CHANNEL_CODE_MAX_LENGTH"
              density="compact"
              hide-details
              mono
              @keydown.enter="confirmCode(channel)"
            />
            <RButton
              variant="flat"
              color="primary"
              size="small"
              :loading="busy.has(channel.id)"
              @click="confirmCode(channel)"
            >
              {{ t("common.confirm") }}
            </RButton>
            <RButton variant="text" size="small" @click="resendCode(channel)">
              {{ t("notifications.channel-resend") }}
            </RButton>
          </div>
        </div>
      </li>
    </ul>

    <div class="r-channels__footer">
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-plus"
        @click="openDialog(null)"
      >
        {{ t("notifications.channel-add") }}
      </RButton>
      <DocsLink
        v-if="channels.length > 0"
        docs="notification-channels"
        :topic="t('notifications.channels')"
      />
    </div>

    <NotificationChannelDialog
      v-model="dialogOpen"
      :channel="editing"
      @saved="onSaved"
    />
  </div>
</template>

<style scoped>
/* Bare Settings tab: the SettingsLayout content column owns the gutters. */
.r-channels {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.r-channels__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.r-channels__list {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  margin: 0;
  padding: 0;
  list-style: none;
}

.r-channel {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
  padding: var(--r-space-3) var(--r-space-3) var(--r-space-3) var(--r-space-4);
  border-radius: var(--r-radius-card);
  background: var(--r-color-surface);
  border: 1px solid var(--r-color-border);
}

.r-channel--off .r-channel__icon,
.r-channel--off .r-channel__text {
  opacity: 0.6;
}

.r-channel__main {
  display: flex;
  align-items: center;
  gap: var(--r-space-3);
}

.r-channel__icon {
  flex-shrink: 0;
}

.r-channel__text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.r-channel__heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--r-space-2);
}

.r-channel__name {
  font-size: var(--r-font-size-md);
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
}

.r-channel__target {
  font-family: var(--r-font-family-mono);
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg-secondary);
  overflow-wrap: anywhere;
}

.r-channel__meta {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--r-font-size-sm);
  color: var(--r-color-fg-muted);
}

.r-channel__meta--error {
  color: var(--r-color-danger);
  overflow-wrap: anywhere;
}

.r-channel__actions {
  display: flex;
  align-items: center;
  gap: var(--r-space-1);
  flex-shrink: 0;
}

.r-channel__confirm {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-2);
  padding-left: calc(36px + var(--r-space-3));
}

.r-channel__code {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--r-space-2);
  max-width: 420px;
}

.r-channel__code-input {
  flex: 1 1 140px;
  min-width: 0;
}

/* On a phone the actions drop under the text so the name keeps its width. */
html[data-bp~="xs"] .r-channel__main {
  flex-wrap: wrap;
}
html[data-bp~="xs"] .r-channel__actions {
  flex-basis: 100%;
  justify-content: flex-end;
}
html[data-bp~="xs"] .r-channel__confirm {
  padding-left: 0;
}
</style>
