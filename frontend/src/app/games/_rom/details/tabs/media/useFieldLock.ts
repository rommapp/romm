import { ref, toValue, type MaybeRefOrGetter } from "vue";
import { useI18n } from "vue-i18n";
import type { LockableField } from "@/__generated__";
import { useRomSync } from "@/app/composables/useRomSync";
import { useSnackbar } from "@/app/composables/useSnackbar";
import romApi from "@/app/services/api/rom";
import type { DetailedRom } from "@/app/stores/roms";

/** Lock and unlock one field of a ROM, saving each change straight away. */
export function useFieldLock(
  rom: MaybeRefOrGetter<DetailedRom>,
  field: LockableField,
) {
  const { t } = useI18n();
  const snackbar = useSnackbar();
  const { refetchRom } = useRomSync();
  const saving = ref(false);

  const isLocked = () => toValue(rom).locked_fields.includes(field);

  async function toggle() {
    if (saving.value) return;
    const { id } = toValue(rom);
    saving.value = true;
    try {
      await romApi.setRomLocks({
        fields: [field],
        locked: !isLocked(),
        romIds: [id],
      });
      await refetchRom(id);
    } catch {
      snackbar.error(t("rom.lock-fields-failed"), {
        icon: "mdi-close-circle",
      });
    } finally {
      saving.value = false;
    }
  }

  return { isLocked, saving, toggle };
}
