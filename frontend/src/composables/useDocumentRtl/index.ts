import { readonly, ref, type Ref } from "vue";
import { isRtl } from "@/utils/direction";

let state: Ref<boolean> | null = null;

/** Whether the document lays out right-to-left; follows `<html dir>`. */
export function useDocumentRtl(): Readonly<Ref<boolean>> {
  if (!state) {
    const root = document.documentElement;
    const rtl = ref(isRtl(root));
    new MutationObserver(() => {
      rtl.value = isRtl(root);
    }).observe(root, { attributes: true, attributeFilter: ["dir"] });
    state = rtl;
  }
  return readonly(state);
}
