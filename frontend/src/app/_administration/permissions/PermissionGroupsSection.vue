<script setup lang="ts">
// PermissionGroupsSection: v2 admin table of permission groups. Mirrors
// UsersSection's layout (table + bottom action button). Reads the shared
// permissionGroups store; create/edit go through GroupFormDialog (which
// refetches the store), delete removes from the store via useConfirm.
import type { Emitter } from "mitt";
import { computed, inject, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import type { PermissionGroupSchema } from "@/__generated__";
import { groupColor } from "@/app/_administration/permissions/groupColor";
import storePermissionGroups from "@/app/_administration/permissions/permissionGroups";
import { useConfirm } from "@/app/composables/useConfirm";
import { useSnackbar } from "@/app/composables/useSnackbar";
import permissionsApi from "@/app/services/api/permissions";
import SettingsSection from "@/app/settings/SettingsSection.vue";
import type { Events } from "@/app/types/emitter";
import {
  RButton,
  RIcon,
  RTable,
  RTag,
  RTextField,
  RTooltip,
  type RTableColumn,
  type RTableSortPayload,
} from "@/lib";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");
const snackbar = useSnackbar();
const confirm = useConfirm();
const groupsStore = storePermissionGroups();

const search = ref("");

const sortKey = ref<"name" | "member_count">("name");
const sortDir = ref<"asc" | "desc">("asc");

const sorted = computed(() => {
  const list = [...groupsStore.groups];
  const asc = sortDir.value === "asc";
  list.sort((a, b) => {
    if (sortKey.value === "member_count") {
      return asc
        ? a.member_count - b.member_count
        : b.member_count - a.member_count;
    }
    return asc ? a.name.localeCompare(b.name) : b.name.localeCompare(a.name);
  });
  return list;
});

const filtered = computed(() => {
  const q = search.value.trim().toLowerCase();
  if (!q) return sorted.value;
  return sorted.value.filter(
    (g) =>
      g.name.toLowerCase().includes(q) ||
      g.description.toLowerCase().includes(q),
  );
});

const columns = computed<RTableColumn[]>(() => [
  {
    key: "name",
    label: t("common.name"),
    sortable: true,
    width: "minmax(0, 1.4fr)",
    skeletonWidth: 160,
  },
  {
    key: "description",
    label: t("settings.description"),
    width: "minmax(0, 2fr)",
    skeletonWidth: 220,
  },
  {
    key: "member_count",
    label: t("settings.group-members"),
    sortable: true,
    width: "minmax(0, 0.8fr)",
    align: "center",
    skeletonWidth: 60,
  },
  {
    key: "actions",
    label: "",
    width: "96px",
    align: "end",
    skeletonWidth: 0,
  },
]);

function onSort({ key, dir }: RTableSortPayload) {
  if (key !== "name" && key !== "member_count") return;
  sortKey.value = key;
  sortDir.value = dir;
}

async function fetchGroups() {
  try {
    await groupsStore.fetch();
  } catch (err) {
    console.error("Failed to load permission groups", err);
  }
}

async function deleteGroup(group: PermissionGroupSchema) {
  const ok = await confirm({
    title: t("common.confirm-deletion"),
    body: t("settings.group-delete-confirm", { name: group.name }),
    confirmText: t("common.delete"),
    tone: "danger",
  });
  if (!ok) return;
  try {
    await permissionsApi.deleteGroup(group.id);
    snackbar.success(t("settings.group-removed", { name: group.name }), {
      icon: "mdi-check-bold",
    });
    groupsStore.remove(group.id);
  } catch (err) {
    const e = err as {
      response?: { data?: { detail?: string }; statusText?: string };
      message?: string;
    };
    snackbar.error(
      t("settings.group-delete-failed", {
        detail:
          e?.response?.data?.detail || e?.response?.statusText || e?.message,
      }),
      { icon: "mdi-close-circle" },
    );
  }
}

onMounted(fetchGroups);
</script>

<template>
  <div class="r-groups">
    <SettingsSection
      :title="t('settings.permission-groups')"
      docs="permission-groups"
      icon="mdi-shield-lock-outline"
    >
      <div class="r-groups__toolbar">
        <RTextField
          v-model="search"
          prefix-label="inline"
          :placeholder="t('common.search')"
          hide-details
          density="compact"
          :aria-label="t('settings.search-groups')"
        >
          <template #prefix-label>
            <RIcon icon="mdi-magnify" size="15" />
          </template>
        </RTextField>
      </div>

      <RTable
        :columns="columns"
        :items="filtered"
        :item-key="(r) => (r as PermissionGroupSchema).id"
        :sort-key="sortKey"
        :sort-dir="sortDir"
        :loading="groupsStore.loading"
        empty-icon="mdi-shield-off-outline"
        :empty-message="t('settings.groups-empty')"
        @update:sort="onSort"
      >
        <template #cell.name="{ row }">
          <div class="r-groups__name">
            <span
              class="r-groups__dot"
              :style="{
                background: groupColor((row as PermissionGroupSchema).color),
              }"
            />
            <span>{{ (row as PermissionGroupSchema).name }}</span>
            <RTag
              v-if="(row as PermissionGroupSchema).is_default"
              tone="brand"
              :text="t('settings.group-default-tag')"
              size="x-small"
            />
            <RTag
              v-if="(row as PermissionGroupSchema).age_limit != null"
              tone="warning"
              prepend-icon="mdi-account-child-outline"
              :text="
                t('settings.age-limit-option', {
                  age: (row as PermissionGroupSchema).age_limit,
                })
              "
              size="x-small"
            />
            <RTag
              v-if="(row as PermissionGroupSchema).system_key"
              tone="info"
              :text="t('settings.group-system-tag')"
              size="x-small"
            />
          </div>
        </template>
        <template #cell.description="{ row }">
          <span class="r-groups__desc">
            {{ (row as PermissionGroupSchema).description || "—" }}
          </span>
        </template>
        <template #cell.member_count="{ row }">
          {{ (row as PermissionGroupSchema).member_count }}
        </template>
        <template #cell.actions="{ row }">
          <div class="r-groups__actions">
            <RTooltip>
              <template #activator="{ props: tipProps }">
                <RButton
                  v-bind="tipProps"
                  variant="text"
                  size="small"
                  icon="mdi-pencil"
                  :aria-label="t('settings.edit-group')"
                  @click="
                    emitter?.emit(
                      'showGroupFormDialog',
                      row as PermissionGroupSchema,
                    )
                  "
                />
              </template>
              <span>{{ t("settings.edit-group") }}</span>
            </RTooltip>
            <RTooltip>
              <template #activator="{ props: tipProps }">
                <RButton
                  v-bind="tipProps"
                  variant="text"
                  size="small"
                  color="danger"
                  icon="mdi-trash-can-outline"
                  :disabled="(row as PermissionGroupSchema).is_default"
                  :aria-label="t('common.delete')"
                  @click="deleteGroup(row as PermissionGroupSchema)"
                />
              </template>
              <span>{{ t("common.delete") }}</span>
            </RTooltip>
          </div>
        </template>
      </RTable>
    </SettingsSection>

    <div class="r-groups__footer">
      <RButton
        variant="flat"
        color="primary"
        prepend-icon="mdi-plus"
        @click="emitter?.emit('showGroupFormDialog', null)"
      >
        {{ t("settings.new-group") }}
      </RButton>
    </div>
  </div>
</template>

<style scoped>
.r-groups {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.r-groups__toolbar {
  padding: 12px 16px;
}
/* The section already draws the card around the table. */
.r-groups :deep(.r-table) {
  border-width: 1px 0 0;
  border-radius: 0;
}
/* A touch more breathing room before the colour dot (and matching header). */
.r-groups :deep(.r-table__header-cell:first-child),
.r-groups :deep(.r-table__cell:first-child) {
  padding-inline-start: 6px;
}
/* In the mobile card-stack that 6px indents the Name line past the other
   captions (Description / Members). Drop it so every caption shares the
   left edge; the row's own padding already provides the inset. */
html[data-bp~="xs"]
  .r-groups
  :deep(.r-table--mobile-stack .r-table__cell:first-child) {
  padding-inline-start: 0;
}
.r-groups__name {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: var(--r-font-weight-semibold);
  min-width: 0;
}
.r-groups__dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex-shrink: 0;
}
.r-groups__desc {
  color: var(--r-color-fg-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* In the mobile card-stack a one-line description clips. Keep it in the
   value column (caption left, description right) but let it wrap over as
   many lines as it needs, at a slightly smaller size for legibility.
   Top-align the cell so the caption lines up with the description's first
   line and the text grows downward instead of centring against it. */
html[data-bp~="xs"]
  .r-groups
  :deep(.r-table--mobile-stack .r-table__cell:has(.r-groups__desc)) {
  align-items: flex-start;
}
html[data-bp~="xs"] .r-groups__desc {
  white-space: normal;
  overflow: visible;
  text-overflow: clip;
  text-align: right;
  font-size: 12px;
  line-height: 1.45;
}
.r-groups__actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.r-groups__footer {
  display: flex;
  gap: 10px;
}
</style>
