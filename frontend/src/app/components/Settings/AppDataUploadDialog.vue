<script setup lang="ts">
// Uploads one app data value. In identity mode the target is
// `identity/<platform slug>`; otherwise the user names the namespace and key.
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useSnackbar } from "@/app/composables/useSnackbar";
import appDataApi, {
  APP_DATA_KEY_MAX_LENGTH,
  APP_DATA_NAME_RE,
  APP_DATA_NAMESPACE_MAX_LENGTH,
  IDENTITY_NAMESPACE,
} from "@/app/services/api/appdata";
import storePlatforms from "@/app/stores/platforms";
import { formatBytes } from "@/app/utils";
import { errorMessage } from "@/app/utils/errorMessage";
import { RButton, RDialog, RDropzone, RSelect, RTextField } from "@/lib";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  identity?: boolean;
  maxValueBytes: number;
  /** The stored values as `namespace/key`, so the button says when it replaces one. */
  existingKeys?: string[];
}>();
const show = defineModel<boolean>({ required: true });
const emit = defineEmits<{ saved: [] }>();

const { t } = useI18n();
const snackbar = useSnackbar();
const platforms = storePlatforms();

const namespace = ref("");
const key = ref("");
const platformSlug = ref<string | undefined>(undefined);
const file = ref<File | null>(null);
const submitting = ref(false);

watch(show, (open) => {
  if (!open) return;
  namespace.value = "";
  key.value = "";
  platformSlug.value = undefined;
  file.value = null;
  if (props.identity) void platforms.fetchPlatforms();
});

// Custom platforms can carry a slug the store would reject as a key.
const platformItems = computed(() =>
  platforms.allPlatforms
    .filter(
      (p) =>
        APP_DATA_NAME_RE.test(p.slug) &&
        p.slug.length <= APP_DATA_KEY_MAX_LENGTH,
    )
    .map((p) => ({ title: p.display_name, value: p.slug }))
    .sort((a, b) => a.title.localeCompare(b.title)),
);

function nameRule(max: number) {
  return (value: string) =>
    (APP_DATA_NAME_RE.test(value) && value.length <= max) ||
    t("settings.appdata-name-hint");
}
const namespaceRules = [nameRule(APP_DATA_NAMESPACE_MAX_LENGTH)];
const keyRules = [nameRule(APP_DATA_KEY_MAX_LENGTH)];

const target = computed<[string, string] | null>(() => {
  if (props.identity) {
    return platformSlug.value ? [IDENTITY_NAMESPACE, platformSlug.value] : null;
  }
  const ns = namespace.value;
  const k = key.value;
  return nameRule(APP_DATA_NAMESPACE_MAX_LENGTH)(ns) === true &&
    nameRule(APP_DATA_KEY_MAX_LENGTH)(k) === true
    ? [ns, k]
    : null;
});

const replaces = computed(
  () =>
    target.value !== null &&
    (props.existingKeys ?? []).includes(target.value.join("/")),
);

const tooLarge = computed(
  () => file.value !== null && file.value.size > props.maxValueBytes,
);

function pick(files: File[]) {
  file.value = files[0] ?? null;
}

async function submit() {
  if (!target.value || !file.value || tooLarge.value) return;
  submitting.value = true;
  try {
    await appDataApi.putAppData(target.value[0], target.value[1], file.value);
    show.value = false;
    emit("saved");
  } catch (err) {
    snackbar.error(
      t("settings.appdata-upload-failed", { detail: errorMessage(err) }),
    );
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <RDialog
    v-model="show"
    :icon="identity ? 'mdi-card-account-details-outline' : 'mdi-upload'"
    :width="480"
    cancelable
  >
    <template #header>
      <span class="r-appdata-upload__title">
        {{
          identity
            ? t("settings.appdata-identity-add")
            : t("settings.appdata-upload-title")
        }}
      </span>
    </template>
    <template #content>
      <div class="r-appdata-upload__form">
        <RSelect
          v-if="identity"
          v-model="platformSlug"
          :items="platformItems"
          :label="t('common.platform')"
          prefix-label="stacked"
          :loading="platforms.allPlatforms.length === 0"
        />
        <template v-else>
          <RTextField
            v-model="namespace"
            :label="t('settings.appdata-namespace')"
            prefix-label="stacked"
            :rules="namespaceRules"
            :hint="t('settings.appdata-name-hint')"
          />
          <RTextField
            v-model="key"
            :label="t('settings.appdata-key')"
            prefix-label="stacked"
            :rules="keyRules"
          />
        </template>
        <RDropzone
          compact
          :title="file ? file.name : t('settings.appdata-choose-file')"
          :hint="
            t('settings.appdata-file-limit', {
              max: formatBytes(maxValueBytes, 0),
            })
          "
          :active-title="t('common.dropzone-drag-over')"
          :input-label="t('settings.appdata-choose-file')"
          @files="pick"
        />
        <p v-if="tooLarge" class="r-appdata-upload__error" role="alert">
          {{
            t("settings.appdata-file-too-large", {
              max: formatBytes(maxValueBytes, 0),
            })
          }}
        </p>
      </div>
    </template>
    <template #footer>
      <RButton
        variant="flat"
        color="primary"
        :loading="submitting"
        :disabled="!target || !file || tooLarge"
        @click="submit"
      >
        {{ replaces ? t("settings.appdata-replace") : t("common.upload") }}
      </RButton>
    </template>
  </RDialog>
</template>

<style scoped>
.r-appdata-upload__title {
  font-weight: var(--r-font-weight-semibold);
}

.r-appdata-upload__form {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-4);
  min-width: 0;
}

.r-appdata-upload__error {
  margin: 0;
  color: var(--r-color-danger);
}
</style>
