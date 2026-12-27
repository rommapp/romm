<script setup lang="ts">
// NotificationChannelDialog: adds or edits a channel, where a blank URL or secret
// keeps the current one. Admins also get every Apprise service and its fields.
import { watchDebounced } from "@vueuse/core";
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type {
  AppriseServiceSchema,
  NotificationChannelMinLevel,
  NotificationChannelSchema,
  NotificationChannelType,
  NotificationChannelUpdatePayload,
  NotificationTopic,
} from "@/__generated__";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import { useCan } from "@/app/composables/useCan";
import notificationChannelApi, {
  type NotificationChannelCreatePayload,
} from "@/app/islands/notification_channels/api";
import AppriseServiceFields from "@/app/islands/notification_channels/components/AppriseServiceFields.vue";
import {
  type AppriseFieldValue,
  CHANNEL_ICONS,
  CHANNEL_LEVELS,
  CHANNEL_TOPICS,
  NOTIFICATION_CHANNEL_ADDRESS_MAX_LENGTH,
  NOTIFICATION_CHANNEL_NAME_MAX_LENGTH,
  NOTIFICATION_CHANNEL_SECRET_MAX_LENGTH,
  NOTIFICATION_CHANNEL_URL_MAX_LENGTH,
  PINNED_APPRISE_SERVICES,
  appriseFieldLabel,
  appriseFieldsPayload,
  initialAppriseValues,
  pinAppriseServices,
} from "@/app/islands/notification_channels/utils";
import storeAuth from "@/app/stores/auth";
import storeHeartbeat from "@/app/stores/heartbeat";
import { errorMessage } from "@/app/utils/errorMessage";
import { joinNames } from "@/app/utils/lists";
import { email as emailRule, notBlank } from "@/app/utils/validation";
import {
  RAlert,
  RButton,
  RCheckbox,
  RDialog,
  RForm,
  RIcon,
  RSelect,
  RTextField,
} from "@/lib";

const props = defineProps<{ channel: NotificationChannelSchema | null }>();
const show = defineModel<boolean>({ required: true });
const emit = defineEmits<{
  saved: [channel: NotificationChannelSchema];
}>();

// The picker holds "webhook", "email", or an Apprise service as "apprise:<id>".
const APPRISE_PREFIX = "apprise:";

const { t, locale } = useI18n();
const auth = storeAuth();
const heartbeat = storeHeartbeat();
const isAdmin = useCan("app.admin");

const formRef = ref<InstanceType<typeof RForm> | null>(null);
const kind = ref("webhook");
const name = ref("");
const url = ref("");
const secret = ref("");
const removeSecret = ref(false);
const address = ref("");
const minLevel = ref<NotificationChannelMinLevel>("info");
const topics = ref<NotificationTopic[]>([]);
const services = ref<AppriseServiceSchema[] | null>(null);
const loadingServices = ref(false);
const appriseValues = ref<Record<string, AppriseFieldValue>>({});
const removedSecrets = ref<string[]>([]);
const pastedUrl = ref("");
const pasteError = ref<string | null>(null);
const filling = ref(false);
// The fields the last pasted URL filled in, so the form can show it did.
const filledFields = ref<string[]>([]);
const saving = ref(false);
const error = ref<string | null>(null);

const editing = computed(() => props.channel !== null);
const emailEnabled = computed(
  () => heartbeat.value.NOTIFICATIONS.EMAIL_ENABLED,
);
const keepsSecret = computed(() => !!props.channel?.has_secret);
const storedSecrets = computed(() => props.channel?.stored_secrets ?? []);
const type = computed<NotificationChannelType>(() =>
  kind.value.startsWith(APPRISE_PREFIX)
    ? "apprise"
    : (kind.value as NotificationChannelType),
);
const service = computed(() => {
  if (type.value !== "apprise") return null;
  const id = kind.value.slice(APPRISE_PREFIX.length);
  return services.value?.find((s) => s.id === id) ?? null;
});

const typeItems = computed(() => [
  { title: t("notifications.channel-type-webhook"), value: "webhook" },
  {
    title: t("notifications.channel-type-email"),
    value: "email",
    disabled: !emailEnabled.value,
  },
  ...pinAppriseServices(services.value ?? []).map((s) => ({
    title: s.name,
    value: `${APPRISE_PREFIX}${s.id}`,
  })),
]);

// Sets RomM's own channels, then the pinned services, apart from the rest.
const lastPinned = computed(() =>
  PINNED_APPRISE_SERVICES.findLast((id) =>
    services.value?.some((s) => s.id === id),
  ),
);
function dividerAfterType(item: { value: string }): boolean {
  if (!services.value?.length) return false;
  return (
    item.value === "email" ||
    item.value === `${APPRISE_PREFIX}${lastPinned.value}`
  );
}

const levelItems = computed(() =>
  CHANNEL_LEVELS.map((value) => ({
    title: t(`notifications.channel-level-${value}`),
    value,
  })),
);

const topicItems = computed(() =>
  CHANNEL_TOPICS.map((value) => ({
    title: t(`notifications.topic-${value}`),
    value,
  })),
);

const isHttpUrl = (value: string) => /^https?:\/\/\S+$/i.test(value.trim());
const nameRules = [notBlank()];
const urlRules = computed(() => [
  (value: string) =>
    (editing.value && !value.trim()) ||
    isHttpUrl(value) ||
    t("notifications.channel-url-invalid"),
]);
const addressRules = [notBlank(), emailRule];

async function loadServices() {
  if (!isAdmin.value || services.value || loadingServices.value) return;
  if (props.channel && props.channel.type !== "apprise") return;
  loadingServices.value = true;
  try {
    const { data } = await notificationChannelApi.getAppriseServices();
    services.value = data;
    // An Apprise channel being edited gets its fields once its service is known.
    resetAppriseValues();
  } catch (err) {
    console.error("Could not load the Apprise services:", err);
    error.value = errorMessage(err, t("notifications.channel-services-failed"));
  } finally {
    loadingServices.value = false;
  }
}

// A service's fields start from its defaults, or from the channel being edited.
function resetAppriseValues() {
  appriseValues.value = service.value
    ? initialAppriseValues(service.value, props.channel?.fields ?? null)
    : {};
  removedSecrets.value = [];
}

// A pasted URL, the service's own (a Discord webhook's) or an Apprise one, fills
// the form in; only the latest paste counts.
let pasteRequest = 0;
// The read in flight, which the field and a save share rather than race.
let reading: { url: string; done: Promise<void> } | null = null;
const parsedUrl = ref("");
const URL_LIKE = /^[a-z][\w+.-]*:\/\/\S+$/i;
// Apprise's own URLs never use http(s), so these are a service's own.
const NATIVE_URL = /^https?:\/\//i;

function clearPaste() {
  pasteRequest++;
  reading = null;
  pastedUrl.value = "";
  parsedUrl.value = "";
  pasteError.value = null;
  filling.value = false;
  filledFields.value = [];
}

// Picking another service by hand starts its form afresh.
function pickKind(value: string) {
  kind.value = value;
  resetAppriseValues();
  clearPaste();
}

watch(show, (open) => {
  if (!open) return;
  const channel = props.channel;
  kind.value =
    channel?.type === "apprise"
      ? `${APPRISE_PREFIX}${channel.service}`
      : (channel?.type ?? "webhook");
  name.value = channel?.name ?? "";
  url.value = "";
  secret.value = "";
  removeSecret.value = false;
  address.value =
    channel?.type === "email" ? channel.target : (auth.user?.email ?? "");
  minLevel.value = channel?.min_level ?? "info";
  topics.value = channel?.topics ? [...channel.topics] : [];
  error.value = null;
  resetAppriseValues();
  clearPaste();
  formRef.value?.resetValidation();
  void loadServices();
});

const nativeUrl = computed(() => !!service.value?.url_fields.length);

const pasteLabel = computed(() =>
  nativeUrl.value && service.value
    ? t("notifications.channel-service-url", { service: service.value.name })
    : t("notifications.channel-paste-url"),
);

const pasteHint = computed(() => {
  if (!service.value) return undefined;
  const filled = service.value.fields.filter((f) =>
    filledFields.value.includes(f.key),
  );
  if (filled.length > 0) {
    const names = filled.map((field) => appriseFieldLabel(field, t));
    return t("notifications.channel-paste-filled", {
      fields: joinNames(names, locale.value),
    });
  }
  if (!nativeUrl.value) return t("notifications.channel-paste-url-hint");
  return editing.value
    ? t("notifications.channel-secret-keep")
    : t("notifications.channel-service-url-hint", {
        service: service.value.name,
      });
});

// A service set up from its own URL needs one when it's added.
const pasteRules = computed(() =>
  nativeUrl.value && !editing.value ? [notBlank()] : [],
);

function fillFromUrl(url: string): Promise<void> {
  if (reading?.url !== url) reading = { url, done: readUrl(url) };
  return reading.done;
}

async function readUrl(url: string) {
  const request = ++pasteRequest;
  filling.value = true;
  pasteError.value = null;
  filledFields.value = [];
  try {
    const { data } = await notificationChannelApi.parseAppriseUrl(url);
    if (request !== pasteRequest) return;
    const found = services.value?.find((s) => s.id === data.service);
    if (!found) {
      pasteError.value = t("notifications.channel-paste-failed");
      return;
    }
    if (editing.value && found.id !== service.value?.id) {
      pasteError.value = t("notifications.channel-paste-other-service", {
        service: found.name,
      });
      return;
    }
    // What's typed beside a service's own URL (a Discord bot name) stays; an
    // Apprise URL carries every option, so the defaults it omits (ntfy's mode) win.
    const typed =
      found.id === service.value?.id && NATIVE_URL.test(url)
        ? Object.fromEntries(
            Object.entries(appriseValues.value).filter(
              ([key]) => !found.url_fields.includes(key),
            ),
          )
        : {};
    kind.value = `${APPRISE_PREFIX}${found.id}`;
    appriseValues.value = initialAppriseValues(found, {
      ...typed,
      ...data.fields,
    });
    removedSecrets.value = [];
    filledFields.value = Object.keys(data.fields);
    parsedUrl.value = url;
  } catch (err) {
    if (request !== pasteRequest) return;
    // A save tries it again.
    reading = null;
    pasteError.value = errorMessage(
      err,
      t("notifications.channel-paste-failed"),
    );
  } finally {
    if (request === pasteRequest) filling.value = false;
  }
}

watchDebounced(
  pastedUrl,
  (url) => {
    const pasted = url.trim();
    if (!pasted) clearPaste();
    else if (URL_LIKE.test(pasted) && pasted !== parsedUrl.value) {
      void fillFromUrl(pasted);
    }
  },
  { debounce: 400 },
);

function targetChanges(): NotificationChannelUpdatePayload {
  switch (type.value) {
    case "email":
      return { address: address.value.trim() };
    case "apprise":
      return service.value
        ? {
            fields: appriseFieldsPayload(
              service.value,
              appriseValues.value,
              removedSecrets.value,
            ),
          }
        : {};
  }
  const changes: NotificationChannelUpdatePayload = {};
  if (url.value.trim()) changes.url = url.value.trim();
  if (removeSecret.value) changes.secret = "";
  else if (secret.value) changes.secret = secret.value;
  return changes;
}

function commonFields() {
  return {
    name: name.value.trim(),
    min_level: minLevel.value,
    topics: topics.value.length > 0 ? topics.value : null,
  };
}

function createPayload(): NotificationChannelCreatePayload {
  const fields = commonFields();
  if (type.value === "email") {
    return { type: "email", address: address.value.trim(), ...fields };
  }
  if (service.value) {
    return {
      type: "apprise",
      service: service.value.id,
      fields: appriseFieldsPayload(service.value, appriseValues.value),
      ...fields,
    };
  }
  return {
    type: "webhook",
    url: url.value.trim(),
    secret: secret.value || null,
    ...fields,
  };
}

async function request() {
  if (!props.channel) return notificationChannelApi.create(createPayload());
  return notificationChannelApi.update(props.channel.id, {
    ...commonFields(),
    ...targetChanges(),
  });
}

async function save() {
  // A URL typed without a pause to read it is read now, and saved only once read.
  const pasted = pastedUrl.value.trim();
  if (service.value && pasted && pasted !== parsedUrl.value) {
    await fillFromUrl(pasted);
    if (parsedUrl.value !== pasted) return;
  }
  const result = await formRef.value?.validate();
  if (!result?.valid || pasteError.value) return;
  saving.value = true;
  error.value = null;
  try {
    const { data } = await request();
    emit("saved", data);
    show.value = false;
  } catch (err) {
    console.error("Could not save the notification channel:", err);
    error.value = errorMessage(err, t("notifications.channel-save-failed"));
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <RDialog
    v-model="show"
    icon="mdi-send-variant-outline"
    :width="560"
    scroll-content
    cancelable
    :cancel-disabled="saving"
  >
    <template #header>
      <span>
        {{
          editing
            ? t("notifications.channel-edit")
            : t("notifications.channel-new")
        }}
      </span>
    </template>
    <template #header-actions>
      <DocsLink
        dialog
        :docs="`notification-${type}`"
        :topic="t('notifications.channels')"
      />
    </template>

    <template #content>
      <RForm ref="formRef" class="r-channel-dialog" @submit="save">
        <RAlert v-if="error" type="error" density="compact" :text="error" />

        <div :class="{ 'r-channel-dialog__pair': !editing }">
          <RSelect
            v-if="!editing"
            :model-value="kind"
            :items="typeItems"
            :prepend-inner-icon="CHANNEL_ICONS[type]"
            :loading="loadingServices"
            :searchable="isAdmin"
            :search-placeholder="t('notifications.channel-search-services')"
            :divider-after="dividerAfterType"
            :hint="
              emailEnabled
                ? undefined
                : t('notifications.channel-email-unavailable')
            "
            prefix-label="stacked"
            @update:model-value="pickKind(String($event))"
          >
            <template #prefix-label>
              <RIcon icon="mdi-shape-outline" size="14" />
              {{ t("notifications.channel-type") }}
            </template>
          </RSelect>
          <RTextField
            v-model="name"
            :rules="nameRules"
            :maxlength="NOTIFICATION_CHANNEL_NAME_MAX_LENGTH"
            prefix-label="stacked"
            required
          >
            <template #prefix-label>
              <RIcon icon="mdi-tag-outline" size="14" />
              {{ t("notifications.channel-name") }}
            </template>
          </RTextField>
        </div>

        <template v-if="type === 'webhook'">
          <RTextField
            v-model="url"
            :rules="urlRules"
            :maxlength="NOTIFICATION_CHANNEL_URL_MAX_LENGTH"
            :placeholder="
              editing ? channel?.target : 'https://example.com/hooks/romm'
            "
            :hint="editing ? t('notifications.channel-url-keep') : undefined"
            autocomplete="off"
            prefix-label="stacked"
            mono
            :required="!editing"
          >
            <template #prefix-label>
              <RIcon icon="mdi-link-variant" size="14" />
              {{ t("notifications.channel-url") }}
            </template>
          </RTextField>
          <RTextField
            v-model="secret"
            type="password"
            :maxlength="NOTIFICATION_CHANNEL_SECRET_MAX_LENGTH"
            :disabled="removeSecret"
            :hint="
              keepsSecret ? t('notifications.channel-secret-keep') : undefined
            "
            autocomplete="new-password"
            prefix-label="stacked"
          >
            <template #prefix-label>
              <RIcon icon="mdi-key-outline" size="14" />
              {{ t("notifications.channel-secret") }}
            </template>
          </RTextField>
          <RCheckbox
            v-if="keepsSecret"
            v-model="removeSecret"
            :label="t('notifications.channel-secret-remove')"
          />
        </template>

        <template v-else-if="type === 'apprise'">
          <template v-if="service">
            <RTextField
              v-model="pastedUrl"
              :label="pasteLabel"
              :hint="pasteHint"
              :placeholder="nativeUrl && editing ? channel?.target : undefined"
              :rules="pasteRules"
              :required="nativeUrl && !editing"
              :error-messages="pasteError ?? undefined"
              :maxlength="NOTIFICATION_CHANNEL_URL_MAX_LENGTH"
              :loading="filling"
              autocomplete="off"
              prefix-label="stacked"
              mono
              @keydown.enter.prevent.stop
            />
            <AppriseServiceFields
              v-model="appriseValues"
              v-model:removed="removedSecrets"
              :service="service"
              :stored="storedSecrets"
              :highlighted="filledFields"
            />
            <RButton
              v-if="service.setup_url"
              class="r-channel-dialog__guide"
              variant="text"
              size="small"
              prepend-icon="mdi-open-in-new"
              :href="service.setup_url"
              target="_blank"
              rel="noopener noreferrer"
            >
              {{
                t("notifications.channel-setup-guide", {
                  service: service.name,
                })
              }}
            </RButton>
          </template>
        </template>

        <RTextField
          v-else
          v-model="address"
          type="email"
          :rules="addressRules"
          :maxlength="NOTIFICATION_CHANNEL_ADDRESS_MAX_LENGTH"
          :hint="t('notifications.channel-address-hint')"
          autocomplete="email"
          prefix-label="stacked"
          required
        >
          <template #prefix-label>
            <RIcon :icon="CHANNEL_ICONS.email" size="14" />
            {{ t("notifications.channel-address") }}
          </template>
        </RTextField>

        <div class="r-channel-dialog__pair">
          <RSelect
            v-model="minLevel"
            :items="levelItems"
            prefix-label="stacked"
            hide-details
          >
            <template #prefix-label>
              <RIcon icon="mdi-filter-outline" size="14" />
              {{ t("notifications.channel-min-level") }}
            </template>
          </RSelect>
          <RSelect
            v-model="topics"
            :items="topicItems"
            :placeholder="t('notifications.channel-topics-all')"
            multiple
            chips
            closable-chips
            prefix-label="stacked"
            hide-details
          >
            <template #prefix-label>
              <RIcon icon="mdi-format-list-checks" size="14" />
              {{ t("notifications.channel-topics") }}
            </template>
          </RSelect>
        </div>
      </RForm>
    </template>

    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-content-save-outline"
        :loading="saving"
        @click="save"
      >
        {{ t("common.save") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-channel-dialog {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}

.r-channel-dialog__pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--r-space-3);
}

html[data-bp~="xs"] .r-channel-dialog__pair {
  grid-template-columns: minmax(0, 1fr);
}

.r-channel-dialog__guide {
  align-self: flex-start;
}
</style>
