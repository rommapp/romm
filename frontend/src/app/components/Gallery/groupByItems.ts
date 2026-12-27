import type { GroupByItem } from "@/app/components/Gallery/GalleryToolbar.vue";
import type { GroupByMode } from "@/app/composables/useGalleryMode";

function item(
  t: (key: string) => string,
  id: GroupByMode,
  icon: string,
  key: string,
): GroupByItem {
  return { id, icon, ariaLabel: t(key), title: t(key) };
}

/** The group-by toggle buttons the gallery toolbars share. Call it inside a
 *  computed so the labels follow the active locale. */
export function sharedGroupByItems(t: (key: string) => string) {
  return {
    flat: item(t, "none", "mdi-view-agenda-outline", "gallery.view-flat"),
    letters: item(
      t,
      "letter",
      "mdi-alphabetical-variant",
      "gallery.view-grouped",
    ),
    sections: item(
      t,
      "letter",
      "mdi-format-list-group",
      "gallery.view-sections",
    ),
  };
}
