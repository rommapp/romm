<script setup lang="ts">
// Collection view: owns the regular / virtual / smart collection
// load flow and the two-tab surface that sits above the gallery:
//   • Library: the gallery (delegated to `GalleryShell`).
//   • Settings: `CollectionSettingsTab` (cover artwork + details +
//     smart criteria + danger zone). Hidden for virtual collections
//     since they have no editable fields.
//
// Layout choice mirrors `Platform.vue`: `CollectionHead` (InfoPanel +
// RTabNav) lives INSIDE the scrolling container of whichever branch
// is active. On Library, it rides in `GalleryShell`'s `#header` slot
// so it scrolls away with the cards (toolbar pins below it). On
// Settings, it sits above the tab body and scrolls with the page
// (GalleryTabShell).
//
// Edit + Delete moved out of the InfoPanel `#actions` kebab and into
// the Settings tab (editable form on top, danger zone at the bottom).
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { onBeforeRouteUpdate, useRoute, useRouter } from "vue-router";
import type { Kind as CollectionKind } from "@/components/Collections/CollectionTile.vue";
import CollectionHead from "@/components/Gallery/CollectionHead.vue";
import CollectionSettingsTab from "@/components/Gallery/CollectionSettingsTab.vue";
import GalleryShell from "@/components/Gallery/GalleryShell.vue";
import GalleryTabShell from "@/components/Gallery/GalleryTabShell.vue";
import { useCan } from "@/composables/useCan";
import { useConfirm } from "@/composables/useConfirm";
import { useIsAlive } from "@/composables/useIsAlive";
import { usePageTitle } from "@/composables/usePageTitle";
import { useRouteQueryParam } from "@/composables/useRouteQueryParam";
import { useSnackbar } from "@/composables/useSnackbar";
import { userStorage } from "@/composables/useUserLocalStorage";
import { useWebpSupport } from "@/composables/useWebpSupport";
import type { RTabNavItem } from "@/lib";
import { ROUTES } from "@/plugins/router";
import collectionApi from "@/services/api/collection";
import romApi from "@/services/api/rom";
import storeAuth from "@/stores/auth";
import storeCollections, {
  type Collection,
  type SmartCollection,
  type VirtualCollection,
} from "@/stores/collections";
import storeGalleryRoms from "@/stores/galleryRoms";
import { collectionCoverList } from "@/utils/collectionCovers";

type AnyCollection = Collection | VirtualCollection | SmartCollection;

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const auth = storeAuth();
const confirm = useConfirm();
const snackbar = useSnackbar();
const collectionsStore = storeCollections();
const galleryRoms = storeGalleryRoms();
const { toWebp } = useWebpSupport();

const notFound = ref(false);
const loading = ref(true);
const currentKind = ref<CollectionKind>("regular");
const currentCollection = ref<AnyCollection | null>(null);
const shellRef = ref<InstanceType<typeof GalleryShell> | null>(null);
const deleting = ref(false);
const randomLoading = ref(false);
const canDownload = useCan("rom.download");

usePageTitle(() => currentCollection.value?.name ?? null);

// Virtual collections are computed (no editable fields), so only
// regular / smart get the Settings tab.
const editableKind = computed<CollectionKind | null>(() => {
  if (currentKind.value === "regular") return "regular";
  if (currentKind.value === "smart") return "smart";
  return null;
});

// Ownership gate for the Settings tab. v1 only renders the drawer's
// edit/delete affordances for owners with `collections.write`. If the
// user can do neither, hide the tab entirely so they don't land on an
// inert form. Mirrors the gate the tab body re-applies internally.
const isOwner = computed(() => {
  const c = currentCollection.value as { user_id?: number | null } | null;
  return !!c && c.user_id != null && c.user_id === auth.user?.id;
});
const showSettingsTab = computed(
  () =>
    !!editableKind.value &&
    isOwner.value &&
    auth.scopes.includes("collections.write"),
);

// Narrowed reference for the Settings tab: `editableKind` rules out
// the virtual branch, so we can hand a `Collection | SmartCollection`
// to the tab without per-template casts.
const editableCollection = computed<Collection | SmartCollection | null>(() =>
  editableKind.value
    ? (currentCollection.value as Collection | SmartCollection)
    : null,
);

// ── Tabs ─────────────────────────────────────────────────────────
type TabId = "library" | "settings";
const TAB_IDS: readonly TabId[] = ["library", "settings"];

const tab = useRouteQueryParam("tab", "library", TAB_IDS);
// Collections without a Settings tab fall back to Library, judged only once
// the routed collection loads: ownership is unknown until then.
watch(
  [tab, showSettingsTab, loading],
  ([current, allowed, pending]) => {
    if (!pending && current === "settings" && !allowed) tab.value = "library";
  },
  { immediate: true },
);

const tabs = computed<RTabNavItem[]>(() => {
  const out: RTabNavItem[] = [{ id: "library", label: t("common.library") }];
  if (showSettingsTab.value) {
    out.push({ id: "settings", label: t("collection.settings") });
  }
  return out;
});

function onTabChange(next: string) {
  tab.value = next as TabId;
}

function onSaved(updated: Collection | SmartCollection) {
  currentCollection.value = updated;
}

const mosaicCovers = computed<string[]>(() => {
  const c = currentCollection.value as {
    path_cover_small?: string | null;
    path_covers_small?: string[];
  } | null;
  if (!c) return [];
  return collectionCoverList(c, toWebp);
});

const description = computed(
  () =>
    (currentCollection.value as { description?: string | null } | null)
      ?.description ?? "",
);

const kindLabel = computed(() => {
  if (currentKind.value === "virtual") return t("common.virtual-collection");
  if (currentKind.value === "smart") return t("common.smart-collection");
  return t("platform.collection");
});

// Leaving for anything that isn't another gallery keeps `currentCollection`
// in place, so the id alone can't see the user walked away.
const alive = useIsAlive();

// Only the newest `loadForRoute` may write to the page or drive the gallery:
// the guard and the route watch both call it, and its read outlives the route.
let loadToken = 0;

function kindFromRoute(
  name: string | symbol | null | undefined,
): CollectionKind {
  if (name === "virtual-collection") return "virtual";
  if (name === "smart-collection") return "smart";
  return "regular";
}

async function ensureLoaded(kind: CollectionKind) {
  if (kind === "regular" && collectionsStore.allCollections.length === 0) {
    await collectionsStore.fetchCollections();
  } else if (
    kind === "virtual" &&
    collectionsStore.virtualCollections.length === 0
  ) {
    const type =
      userStorage.getItem("settings.virtualCollectionType") ?? "collection";
    await collectionsStore.fetchVirtualCollections(type);
  } else if (
    kind === "smart" &&
    collectionsStore.smartCollections.length === 0
  ) {
    await collectionsStore.fetchSmartCollections();
  }
}

function findById(kind: CollectionKind, id: string): AnyCollection | undefined {
  if (kind === "regular") {
    return collectionsStore.allCollections.find((c) => String(c.id) === id);
  }
  if (kind === "virtual") {
    return collectionsStore.virtualCollections.find((c) => String(c.id) === id);
  }
  return collectionsStore.smartCollections.find((c) => String(c.id) === id);
}

// The head band renders a ROM count the store's once-per-session lists cannot
// keep in step with the gallery below it.
function refreshFromServer(
  kind: CollectionKind,
  id: string,
): Promise<AnyCollection | null> {
  if (kind === "regular") return collectionsStore.refreshCollection(Number(id));
  if (kind === "virtual") return collectionsStore.refreshVirtualCollection(id);
  return collectionsStore.refreshSmartCollection(Number(id));
}

async function loadForRoute(kind: CollectionKind, id: string) {
  const token = ++loadToken;
  loading.value = true;
  currentKind.value = kind;
  // The list is unused here, but the surfaces reachable from this page read it
  // (the add-to-collection dialog).
  const [fresh] = await Promise.all([
    refreshFromServer(kind, id),
    ensureLoaded(kind),
  ]);
  if (token !== loadToken || !alive.value) return;
  loading.value = false;
  const collection = fresh ?? findById(kind, id);
  if (!collection) {
    notFound.value = true;
    currentCollection.value = null;
    return;
  }
  notFound.value = false;
  currentCollection.value = collection;

  galleryRoms.resetGallery();
  if (kind === "regular") {
    galleryRoms.setCurrentCollection(collection as Collection);
  } else if (kind === "virtual") {
    galleryRoms.setCurrentVirtualCollection(collection as VirtualCollection);
  } else {
    galleryRoms.setCurrentSmartCollection(collection as SmartCollection);
  }

  // The platforms in a link apply only after the platform list loads, so
  // fetching sooner would load the whole collection first.
  if (route.query.platforms) {
    await galleryRoms.awaitPlatforms();
    if (token !== loadToken || !alive.value) return;
  }
  await galleryRoms.fetchInitialMetadata();
  await nextTick();
  shellRef.value?.applyRestoredScroll();
}

onMounted(() => {
  void loadForRoute(kindFromRoute(route.name), String(route.params.collection));
});

onBeforeRouteUpdate((to, from) => {
  // `loadForRoute` resets the gallery, so running it for a query-only
  // change (sort, filters, search) would blank and re-bootstrap the
  // collection already on screen.
  if (to.path === from.path) return;
  void loadForRoute(kindFromRoute(to.name), String(to.params.collection));
});

watch(
  () => [route.name, route.params.collection] as const,
  ([name, id]) => {
    if (id == null) return;
    void loadForRoute(kindFromRoute(name), String(id));
  },
);

// Adopt the store's copy when a refresh replaces it, so a scan landing while
// this page is open corrects the head band too.
watch(
  () => findById(currentKind.value, String(route.params.collection)),
  (fresh) => {
    if (fresh) currentCollection.value = fresh;
  },
);

// ── Download ───────────────────────────────────────────────────
// Triggered from the InfoPanel's download button. Delegates to the
// API's bulk-download endpoint, which streams a ZIP of all ROMs in the
// collection. The endpoint is smart enough to handle regular / virtual
// / smart collections, so we just pass the right ID and let it figure
// out which ROMs to include.
function onDownload() {
  const c = currentCollection.value;
  if (!c || !c.rom_count) return;
  const kind = currentKind.value;
  void romApi.bulkDownloadRoms({
    collectionId: kind === "regular" ? Number(c.id) : undefined,
    virtualCollectionId: kind === "virtual" ? String(c.id) : undefined,
    smartCollectionId: kind === "smart" ? Number(c.id) : undefined,
    filename: `${c.name}.zip`,
  });
  snackbar.info(t("gallery.selection-download-many", { n: c.rom_count }));
}

// ── Random ROM ──────────────────────────────────────────────────
// Pick one game from this collection and jump to its details. The scope is
// keyed off the collection kind so regular / virtual / smart all route
// to the correct filter param (the same split the download flow uses).
function randomScope(): {
  collectionId?: number;
  virtualCollectionId?: string;
  smartCollectionId?: number;
} {
  const c = currentCollection.value;
  if (!c) return {};
  if (currentKind.value === "virtual")
    return { virtualCollectionId: String(c.id) };
  if (currentKind.value === "smart") return { smartCollectionId: Number(c.id) };
  return { collectionId: Number(c.id) };
}

// `/roms/random` samples the pick server-side, so one request resolves it
// whatever the collection holds. `null` means the collection holds no roms.
async function onRandomGame() {
  const c = currentCollection.value;
  if (!c || randomLoading.value) return;
  randomLoading.value = true;
  const scopeId = c.id;
  // A pick from the collection the user just left leads nowhere useful.
  const stale = () => !alive.value || currentCollection.value?.id !== scopeId;
  try {
    const { data } = await romApi.getRandomRom(randomScope());
    if (stale()) return;
    if (!data) {
      snackbar.info(t("collection.empty"));
      return;
    }
    void router.push({ name: ROUTES.ROM, params: { rom: data.id } });
  } catch {
    if (!stale()) snackbar.error(t("platform.random-rom-error"));
  } finally {
    randomLoading.value = false;
  }
}

// ── Delete ──────────────────────────────────────────────────────
// Mirrors the Platform.vue admin flow: confirm dialog with
// `requireTyped` on the collection name, then API call → store remove
// → snackbar → navigate back to the index. Triggered from
// `CollectionSettingsTab`'s danger zone.
async function onDelete() {
  const c = currentCollection.value;
  if (!c || !editableKind.value) return;
  const ok = await confirm({
    title: t("collection.delete-collection", "Delete collection"),
    body: t("collection.delete-collection-body", {
      name: c.name,
      count: c.rom_count,
    }),
    confirmText: t("collection.delete-collection", "Delete collection"),
    tone: "danger",
    requireTyped: c.name,
  });
  if (!ok) return;

  deleting.value = true;
  try {
    if (editableKind.value === "smart") {
      await collectionApi.deleteSmartCollection((c as SmartCollection).id);
      collectionsStore.removeSmartCollection(c as SmartCollection);
    } else {
      await collectionApi.deleteCollection({ collection: c as Collection });
      collectionsStore.removeCollection(c as Collection);
    }
    snackbar.success(t("collection.collection-deleted", { name: c.name }), {
      icon: "mdi-check-bold",
    });
    void router.push({ name: ROUTES.COLLECTIONS_INDEX });
  } catch (err) {
    const e = err as {
      response?: { data?: { msg?: string; detail?: string } };
      message?: string;
    };
    snackbar.error(
      t("collection.delete-collection-failed", {
        error:
          e?.response?.data?.msg ||
          e?.response?.data?.detail ||
          e?.message ||
          t("common.unknown-error"),
      }),
      { icon: "mdi-close-circle" },
    );
  } finally {
    deleting.value = false;
  }
}
</script>

<template>
  <!-- LIBRARY: full GalleryShell with CollectionHead in #header so
       the head band scrolls naturally with the cards and the toolbar
       pins below it. -->
  <GalleryShell
    v-if="tab === 'library'"
    ref="shellRef"
    :has-header="!!currentCollection"
    :search-placeholder="t('collection.search-collection')"
    :empty-message="t('collection.empty')"
    :not-found="notFound"
    :not-found-message="t('collection.not-found')"
    :skeleton-row-count="4"
    :scope-total="currentCollection?.rom_count"
  >
    <template #header>
      <CollectionHead
        v-if="currentCollection"
        :collection="currentCollection"
        :kind="currentKind"
        :kind-label="kindLabel"
        :description="description"
        :covers="mosaicCovers"
        :tab="tab"
        :tabs="tabs"
        :can-download="canDownload"
        :random-loading="randomLoading"
        @update:tab="onTabChange"
        @random="onRandomGame"
        @download="onDownload"
      />
    </template>
  </GalleryShell>

  <!-- SETTINGS: the same CollectionHead above the tab body. -->
  <GalleryTabShell v-else>
    <template #head>
      <CollectionHead
        v-if="currentCollection"
        :collection="currentCollection"
        :kind="currentKind"
        :kind-label="kindLabel"
        :description="description"
        :covers="mosaicCovers"
        :tab="tab"
        :tabs="tabs"
        :can-download="canDownload"
        :random-loading="randomLoading"
        @update:tab="onTabChange"
        @random="onRandomGame"
        @download="onDownload"
      />
    </template>
    <CollectionSettingsTab
      v-if="editableKind && editableCollection"
      :kind="editableKind"
      :collection="editableCollection"
      :deleting="deleting"
      @saved="onSaved"
      @delete="onDelete"
    />
  </GalleryTabShell>
</template>
