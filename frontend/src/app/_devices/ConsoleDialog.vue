<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import type { ConsoleProbeResponse, DeviceSchema } from "@/__generated__";
import {
  CONSOLES,
  type ConsoleKind,
  consoleKindOf,
} from "@/app/_devices/consoles";
import deviceApi from "@/app/services/api/device";
import { errorMessage } from "@/app/utils/errorMessage";
import { notBlank, port, portNumber } from "@/app/utils/validation";
import { RAlert, RButton, RDialog, RForm, RSelect, RTextField } from "@/lib";

export interface ConsoleDraft {
  client: ConsoleKind;
  name: string;
  ip_address: string;
  sync_config: { ftp_port: number; user_id: string };
}

const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    /** The console to edit; null adds a new one. */
    device?: DeviceSchema | null;
    busy?: boolean;
  }>(),
  { device: null, busy: false },
);

const emit = defineEmits<{
  (e: "update:modelValue", value: boolean): void;
  (e: "submit", draft: ConsoleDraft): void;
}>();

const { t } = useI18n();

const kinds = computed(() =>
  (Object.keys(CONSOLES) as ConsoleKind[]).map((kind) => ({
    title: t(CONSOLES[kind].titleKey),
    value: kind,
  })),
);

interface Form {
  client: ConsoleKind;
  name: string;
  ip_address: string;
  ftp_port: string;
  user_id: string;
}

function formOf(device: DeviceSchema | null): Form {
  const client = consoleKindOf(device?.client) ?? "ps3";
  const config = device?.sync_config ?? {};
  return {
    client,
    name: device?.name ?? t(CONSOLES[client].titleKey),
    ip_address: device?.ip_address ?? "",
    ftp_port: String(config.ftp_port ?? CONSOLES[client].ftpPort),
    user_id: typeof config.user_id === "string" ? config.user_id : "",
  };
}

const form = ref<Form>(formOf(props.device));
const formRef = ref<InstanceType<typeof RForm> | null>(null);
const valid = ref(false);
const rules = [notBlank()];
const portRules = [notBlank(), port];
const canSubmit = computed(() => valid.value && !props.busy);

const probing = ref(false);
const probe = ref<ConsoleProbeResponse | null>(null);
const probeError = ref<string | null>(null);

const destination = computed(
  () =>
    `${form.value.client}|${form.value.ip_address.trim()}:${form.value.ftp_port}`,
);
const ftpPort = computed(() => portNumber(form.value.ftp_port));
const canProbe = computed(
  () =>
    !!form.value.ip_address.trim() && ftpPort.value !== null && !probing.value,
);

const listedUsers = computed(() => probe.value?.users ?? []);

// The profile already set stays selectable even when the console doesn't list it.
const userItems = computed(() => {
  const current = form.value.user_id.trim();
  const users =
    current && !listedUsers.value.some((u) => u.id === current)
      ? [{ id: current, name: null }, ...listedUsers.value]
      : listedUsers.value;
  return users.map((u) => ({
    title: u.name ? `${u.name} (${u.id})` : u.id,
    value: u.id,
  }));
});

const probeAlert = computed(() => {
  if (probeError.value) {
    return { type: "error" as const, text: probeError.value };
  }
  const p = probe.value;
  if (!p) return null;
  const warning = !p.reachable
    ? "unreachable"
    : !p.is_ftp
      ? "no-ftp"
      : !p.users.length
        ? "no-users"
        : null;
  return {
    type: warning ? ("warning" as const) : ("success" as const),
    text: t(`settings.console-test-${warning ?? "ok"}`),
  };
});

function clearProbe(): void {
  probe.value = null;
  probeError.value = null;
}

// A result describes one address, so it is cleared when the address changes.
watch(destination, clearProbe);

async function testConnection(): Promise<void> {
  if (!canProbe.value) return;
  const tested = destination.value;
  const f = form.value;
  const ftp_port = ftpPort.value;
  probing.value = true;
  clearProbe();
  try {
    const { data } = await deviceApi.probeConsole({
      client: f.client,
      ip_address: f.ip_address.trim(),
      ftp_port,
    });
    if (tested !== destination.value) return;
    probe.value = data;
    const [first] = data.users;
    if (first && !f.user_id.trim()) f.user_id = first.id;
  } catch (error) {
    if (tested === destination.value) probeError.value = errorMessage(error);
  } finally {
    probing.value = false;
  }
}

// A new console of another kind takes that kind's defaults, unless edited.
watch(
  () => form.value.client,
  (kind, previous) => {
    const f = form.value;
    if (props.device || kind === previous) return;
    if (f.ftp_port === String(CONSOLES[previous].ftpPort)) {
      f.ftp_port = String(CONSOLES[kind].ftpPort);
    }
    if (f.name === t(CONSOLES[previous].titleKey)) {
      f.name = t(CONSOLES[kind].titleKey);
    }
  },
);

// Reopening resets the form, so a cancelled edit does not carry over.
watch(
  () => props.modelValue,
  (open) => {
    if (!open) return;
    form.value = formOf(props.device);
    clearProbe();
  },
  { immediate: true },
);

function close(): void {
  emit("update:modelValue", false);
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return;
  const result = await formRef.value?.validate();
  const ftp_port = ftpPort.value;
  if ((result && !result.valid) || ftp_port === null) return;
  const f = form.value;
  emit("submit", {
    client: f.client,
    name: f.name.trim(),
    ip_address: f.ip_address.trim(),
    sync_config: { ftp_port, user_id: f.user_id.trim() },
  });
}
</script>

<template>
  <RDialog
    :model-value="modelValue"
    icon="mdi-gamepad-variant-outline"
    :width="520"
    cancelable
    :cancel-disabled="busy"
    @update:model-value="
      (v) => {
        if (!v) close();
      }
    "
  >
    <template #header>
      <span>
        {{ device ? t("settings.console-edit") : t("settings.console-add") }}
      </span>
    </template>

    <template #content>
      <RForm
        ref="formRef"
        v-model="valid"
        class="r-console-dialog"
        @submit="submit"
      >
        <RSelect
          v-model="form.client"
          :items="kinds"
          :label="t('settings.console-kind')"
          prefix-label="stacked"
          :disabled="!!device"
          hide-details
        />

        <RAlert
          type="info"
          variant="translucent"
          density="compact"
          :text="t('settings.console-dialog-intro')"
        />

        <RTextField
          v-model="form.name"
          :label="t('common.name')"
          prefix-label="stacked"
          :rules="rules"
          :maxlength="255"
          required
        />

        <div class="r-console-dialog__row">
          <!-- eslint-disable vuejs-accessibility/no-autofocus -- the address is what a new console needs first -->
          <RTextField
            v-model="form.ip_address"
            class="r-console-dialog__grow"
            :label="t('settings.console-ip-address')"
            prefix-label="stacked"
            placeholder="192.168.1.115"
            inputmode="decimal"
            :rules="rules"
            :autofocus="!device"
            required
          />
          <!-- eslint-enable vuejs-accessibility/no-autofocus -->
          <RTextField
            v-model="form.ftp_port"
            class="r-console-dialog__narrow"
            type="number"
            :label="t('settings.console-ftp-port')"
            prefix-label="stacked"
            :rules="portRules"
            required
          />
        </div>

        <div class="r-console-dialog__probe">
          <RButton
            variant="translucent"
            prepend-icon="mdi-lan-connect"
            :loading="probing"
            :disabled="!canProbe"
            @click="testConnection"
          >
            {{ t("settings.console-test") }}
          </RButton>
          <RAlert
            v-if="probeAlert"
            class="r-console-dialog__grow"
            :type="probeAlert.type"
            variant="translucent"
            density="compact"
            :text="probeAlert.text"
          />
        </div>

        <RSelect
          v-if="listedUsers.length"
          v-model="form.user_id"
          :items="userItems"
          :label="t('settings.console-user')"
          prefix-label="stacked"
          :rules="rules"
          required
        />
        <RTextField
          v-else
          v-model="form.user_id"
          :label="t('settings.console-user')"
          :hint="t('settings.console-user-hint')"
          prefix-label="stacked"
          :placeholder="form.client === 'ps3' ? '00000001' : '1cabafc9'"
          :rules="rules"
          required
        />
      </RForm>
    </template>

    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-check"
        :loading="busy"
        :disabled="!canSubmit"
        @click="submit"
      >
        {{ t("common.save") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-console-dialog {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3);
}

.r-console-dialog__row {
  display: flex;
  gap: var(--r-space-3);
  align-items: flex-start;
}

.r-console-dialog__grow {
  flex: 1 1 0;
  min-width: 0;
}

.r-console-dialog__narrow {
  flex: 0 0 112px;
}

.r-console-dialog__probe {
  display: flex;
  gap: var(--r-space-3);
  align-items: center;
}
</style>

<style>
html[data-bp~="xs"] .r-console-dialog__row,
html[data-bp~="xs"] .r-console-dialog__probe {
  flex-direction: column;
  align-items: stretch;
}

html[data-bp~="xs"] .r-console-dialog__narrow {
  flex-basis: auto;
}
</style>
