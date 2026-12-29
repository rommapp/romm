import type { Emitter } from "mitt";
import { storeToRefs } from "pinia";
import collectionApi from "@/app/services/api/collection";
import storeCollections from "@/app/stores/collections";
import type { SimpleRom } from "@/app/stores/roms";
import type { Events } from "@/app/types/emitter";
import i18n from "@/locales";

export function useFavoriteToggle(emitter?: Emitter<Events>) {
  const collectionsStore = storeCollections();
  const { favoriteCollection } = storeToRefs(collectionsStore);

  async function ensureFavoriteCollection() {
    if (favoriteCollection.value) return favoriteCollection.value;
    // Attempt to refetch collections if not already present
    if (!collectionsStore.allCollections.length) {
      await collectionsStore.fetchCollections();
    }
    if (favoriteCollection.value) return favoriteCollection.value;
    // Create if still missing
    const data = await collectionApi.createCollection({
      collection: {
        name: "Favorites",
        rom_ids: [],
        is_favorite: true,
        is_public: false,
      },
    });
    collectionsStore.addCollection(data);
    emitter?.emit("snackbarShow", {
      msg: i18n.global.t("collection.created-success", { name: data.name }),
      icon: "mdi-check-bold",
      color: "green",
      timeout: 2000,
    });
    return data;
  }

  function isFavorite(rom: SimpleRom) {
    return collectionsStore.isFavorite(rom);
  }

  async function toggleFavorite(rom: SimpleRom) {
    const fav = await ensureFavoriteCollection();
    const currentlyFav = fav.rom_ids?.includes(rom.id) ?? false;

    try {
      const { data } = currentlyFav
        ? await collectionApi.removeRomsFromCollection(fav.id, [rom.id])
        : await collectionApi.addRomsToCollection(fav.id, [rom.id]);

      collectionsStore.updateCollection(data);

      emitter?.emit("snackbarShow", {
        msg: i18n.global.t(
          currentlyFav
            ? "rom.removed-from-collection"
            : "rom.added-to-collection",
          { rom: rom.name, collection: data.name },
        ),
        icon: "mdi-check-bold",
        color: "green",
        timeout: 2000,
      });
    } catch (error: unknown) {
      const detail = (error as { response?: { data?: { detail?: string } } })
        ?.response?.data?.detail;
      emitter?.emit("snackbarShow", {
        msg: detail || i18n.global.t("gallery.selection-favorite-fail"),
        icon: "mdi-close-circle",
        color: "red",
      });
      throw error;
    } finally {
      emitter?.emit("showLoadingDialog", { loading: false, scrim: false });
    }
  }

  return {
    favoriteCollection,
    ensureFavoriteCollection,
    toggleFavorite,
    isFavorite,
  };
}

export default useFavoriteToggle;
