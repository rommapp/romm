<script setup lang="ts">
import type { Emitter } from "mitt";
import { computed, inject, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { DeviceSchema } from "@/__generated__/models/DeviceSchema";
import CreateClientTokenDialog from "@/app/_client-api-tokens/CreateClientTokenDialog.vue";
import ScopeCell from "@/app/_client-api-tokens/ScopeCell.vue";
import clientTokenApi, {
  type ClientTokenSchema,
} from "@/app/_client-api-tokens/api/client-token";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import { useConfirm } from "@/app/composables/useConfirm";
import { useFetchState } from "@/app/composables/useFetchState";
import { useSnackbar } from "@/app/composables/useSnackbar";
import deviceApi from "@/app/services/api/device";
import type { Events } from "@/app/types/emitter";
import { formatTimestamp } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import {
  RButton,
  RChip,
  RIcon,
  RSwitch,
  RTable,
  RTextField,
  type RTableColumn,
  type RTableSortPayload,
} from "@/lib";
import { useBreakpoint } from "@/lib/composables/useBreakpoint";

const { xs } = useBreakpoint();
const { t, locale } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");
const snackbar = useSnackbar();
const confirm = useConfirm();

const {
  state: tokens,
  isLoading: loading,
  execute: fetchTokens,
} = useFetchState(
  () => clientTokenApi.fetchTokens().then(({ data }) => data),
  [],
  { onError: (error) => console.error(error) },
);
const { state: devices } = useFetchState(
  () => deviceApi.fetchDevices().then(({ data }) => data),
  [],
  { onError: (error) => console.error(error) },
);
const search = ref("");

const devicesById = computed(() => {
  const map = new Map<string, DeviceSchema>();
  for (const d of devices.value) map.set(d.id, d);
  return map;
});

type SortKey = "name" | "expires_at" | "last_used_at";
const sortKey = ref<SortKey>("name");
const sortDir = ref<"asc" | "desc">("asc");

function compareNullable(a: string | null, b: string | null, asc: boolean) {
  if (!a && !b) return 0;
  if (!a) return asc ? 1 : -1;
  if (!b) return asc ? -1 : 1;
  return asc ? a.localeCompare(b) : b.localeCompare(a);
}

const sortedTokens = computed(() => {
  const list = [...tokens.value];
  const asc = sortDir.value === "asc";
  list.sort((a, b) => {
    if (sortKey.value === "name") {
      return asc ? a.name.localeCompare(b.name) : b.name.localeCompare(a.name);
    }
    return compareNullable(a[sortKey.value], b[sortKey.value], asc);
  });
  return list;
});

const filteredTokens = computed(() => {
  const q = search.value.trim().toLowerCase();
  if (!q) return sortedTokens.value;
  return sortedTokens.value.filter(
    (t) =>
      t.name.toLowerCase().includes(q) ||
      t.scopes.some((s) => s.toLowerCase().includes(q)),
  );
});

const columns = computed<RTableColumn[]>(() => [
  {
    key: "name",
    label: t("common.name"),
    sortable: true,
    width: "minmax(0, 1fr)",
    skeletonWidth: 140,
  },
  {
    key: "scopes",
    label: t("settings.client-token-scopes"),
    width: "minmax(0, 1fr)",
    skeletonWidth: 220,
  },
  {
    key: "expires_at",
    label: t("settings.users-tokens-expires"),
    sortable: true,
    width: "minmax(0, 1fr)",
    skeletonWidth: 110,
  },
  {
    key: "last_used_at",
    label: t("settings.users-tokens-last-used"),
    sortable: true,
    width: "minmax(0, 1fr)",
    skeletonWidth: 110,
  },
  {
    key: "enabled",
    label: t("settings.users-enabled"),
    width: "90px",
    align: "center",
    skeletonWidth: 36,
  },
  {
    key: "actions",
    label: "",
    width: "128px",
    align: "end",
    skeletonWidth: 0,
  },
]);

function onSort({ key, dir }: RTableSortPayload) {
  if (key !== "name" && key !== "expires_at" && key !== "last_used_at") return;
  sortKey.value = key;
  sortDir.value = dir;
}

function openCreate() {
  emitter?.emit("showCreateClientTokenDialog", null);
}

function openEdit(token: ClientTokenSchema) {
  emitter?.emit("showEditClientTokenDialog", token);
}

function openRegenerate(token: ClientTokenSchema) {
  emitter?.emit("showRegenerateClientTokenDialog", token);
}

// The list is a shallow ref, so a row is replaced rather than edited in place.
function setEnabled(tokenId: number, enabled: boolean) {
  tokens.value = tokens.value.map((token) =>
    token.id === tokenId ? { ...token, enabled } : token,
  );
}

// Overlapping updates could land out of order and leave the switch wrong.
const togglingIds = new Set<number>();

async function toggleEnabled(token: ClientTokenSchema, enabled: boolean) {
  if (togglingIds.has(token.id)) return;
  togglingIds.add(token.id);
  setEnabled(token.id, enabled);
  try {
    await clientTokenApi.updateToken(token.id, { enabled });
  } catch (err) {
    setEnabled(token.id, !enabled);
    snackbar.error(errorMessage(err, t("settings.failed-to-update-token")), {
      icon: "mdi-close-circle",
    });
  } finally {
    togglingIds.delete(token.id);
  }
}

async function deleteToken(token: ClientTokenSchema) {
  const ok = await confirm({
    title: t("common.confirm-deletion"),
    body: t("settings.client-token-confirm-delete"),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!ok) return;
  try {
    await clientTokenApi.deleteToken(token.id);
    tokens.value = tokens.value.filter((t) => t.id !== token.id);
    snackbar.success(t("settings.client-token-deleted"), {
      icon: "mdi-check-bold",
    });
  } catch (err) {
    const e = err as {
      response?: { data?: { detail?: string }; statusText?: string };
      message?: string;
    };
    snackbar.error(
      t("settings.unable-to-delete-token", {
        detail:
          e?.response?.data?.detail || e?.response?.statusText || e?.message,
      }),
      { icon: "mdi-close-circle" },
    );
  }
}
</script>

<template>
  <div class="r-section-stack">
    <div class="r-tok__toolbar">
      <RTextField
        v-model="search"
        prefix-label="inline"
        :placeholder="t('common.search')"
        hide-details
        density="compact"
        :aria-label="t('settings.search-tokens')"
      >
        <template #prefix-label>
          <RIcon icon="mdi-magnify" size="15" />
        </template>
      </RTextField>
      <DocsLink
        v-if="xs"
        docs="client-api-tokens"
        :topic="t('settings.client-api-tokens')"
      />
    </div>

    <RTable
      :columns="columns"
      :items="filteredTokens"
      :item-key="(r) => (r as ClientTokenSchema).id"
      :sort-key="sortKey"
      :sort-dir="sortDir"
      :loading="loading"
      empty-icon="mdi-key-outline"
      :empty-message="t('settings.no-tokens-help')"
      class="r-tok__table"
      @update:sort="onSort"
    >
      <template v-if="!xs" #header.actions>
        <DocsLink
          docs="client-api-tokens"
          :topic="t('settings.client-api-tokens')"
        />
      </template>
      <template #cell.name="{ row }">
        <div class="r-tok__name-cell">
          <span class="r-tok__name">{{ (row as ClientTokenSchema).name }}</span>
          <RChip
            v-if="
              (row as ClientTokenSchema).device_id &&
              devicesById.get((row as ClientTokenSchema).device_id!)
            "
            size="x-small"
            color="primary"
            variant="outlined"
            prepend-icon="mdi-devices"
          >
            {{
              devicesById.get((row as ClientTokenSchema).device_id!)?.name ??
              (row as ClientTokenSchema).device_id
            }}
          </RChip>
        </div>
      </template>
      <template #cell.scopes="{ row }">
        <ScopeCell :scopes="(row as ClientTokenSchema).scopes" />
      </template>
      <template #cell.expires_at="{ row }">
        <span class="r-tok__meta">
          {{
            (row as ClientTokenSchema).expires_at
              ? formatTimestamp((row as ClientTokenSchema).expires_at!, locale)
              : t("settings.client-token-expiry-never")
          }}
        </span>
      </template>
      <template #cell.last_used_at="{ row }">
        <span class="r-tok__meta">
          {{
            (row as ClientTokenSchema).last_used_at
              ? formatTimestamp(
                  (row as ClientTokenSchema).last_used_at!,
                  locale,
                )
              : "—"
          }}
        </span>
      </template>
      <template #cell.enabled="{ row }">
        <RSwitch
          :model-value="(row as ClientTokenSchema).enabled"
          :aria-label="
            t('settings.client-token-enabled', {
              name: (row as ClientTokenSchema).name,
            })
          "
          @update:model-value="
            (v) => toggleEnabled(row as ClientTokenSchema, v)
          "
        />
      </template>
      <template #cell.actions="{ row }">
        <div class="r-tok__actions">
          <RButton
            variant="text"
            size="small"
            icon="mdi-pencil"
            :aria-label="t('settings.edit-api-token')"
            :title="t('common.edit')"
            @click="openEdit(row as ClientTokenSchema)"
          />
          <RButton
            variant="text"
            size="small"
            icon="mdi-refresh"
            :aria-label="t('settings.regenerate-token')"
            :title="t('settings.regenerate-token-tooltip')"
            @click="openRegenerate(row as ClientTokenSchema)"
          />
          <RButton
            variant="text"
            size="small"
            icon="mdi-trash-can-outline"
            color="danger"
            :aria-label="t('common.delete')"
            :title="t('common.delete')"
            class="r-tok__delete"
            @click="deleteToken(row as ClientTokenSchema)"
          />
        </div>
      </template>
    </RTable>
    <div>
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-plus"
        @click="openCreate"
      >
        {{ t("common.create") }}
      </RButton>
    </div>

    <CreateClientTokenDialog @saved="fetchTokens" />
  </div>
</template>

<style scoped>
.r-tok__toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
}
.r-tok__name-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  min-width: 0;
}

.r-tok__name {
  font-weight: var(--r-font-weight-semibold);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}

.r-tok__meta {
  color: var(--r-color-fg-muted);
  white-space: nowrap;
}

.r-tok__actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

/* Dimmed at rest, full red on hover. RButton's text variant uses
   `var(--r-button-color)` for the icon colour; setting that token directly
   on the button root drives both states without a :deep selector. */
.r-tok__delete {
  --r-button-color: color-mix(in srgb, var(--r-color-danger) 70%, transparent);
}
.r-tok__delete:hover {
  --r-button-color: var(--r-color-danger);
}
</style>
