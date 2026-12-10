/* eslint-disable vue/one-component-per-file */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, ref } from "vue";
import storeCollections, {
  type Collection,
  type SmartCollection,
  type VirtualCollection,
} from "@/stores/collections";
import { collectionFixture } from "@/utils/collection.fixtures";
import CollectionsIndex from "./CollectionsIndex.vue";

vi.mock("vue-i18n");

// Plain object rather than a reactive route: every test sets the query
// before mounting, which is when the view reads it.
const { routeState, routerState, searchState } = vi.hoisted(() => ({
  routeState: { path: "/collections", query: {} as Record<string, string> },
  routerState: { replace: vi.fn() },
  searchState: { term: "" },
}));

vi.mock("vue-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue-router")>()),
  useRoute: () => routeState,
  useRouter: () => ({
    ...routerState,
    currentRoute: { value: routeState },
  }),
}));

vi.mock("@/lib", () => ({
  RDivider: defineComponent({ template: "<hr />" }),
  RButton: defineComponent({
    props: { disabled: { type: Boolean, default: false } },
    emits: ["click"],
    template:
      '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  }),
  RIcon: defineComponent({ template: "<i />" }),
  RLetterHeading: defineComponent({
    props: { label: { type: String, default: "" } },
    template: "<h2>{{ label }}</h2>",
  }),
  REmptyState: defineComponent({
    props: { title: { type: String, default: "" } },
    template:
      '<div class="empty-state">{{ title }}<slot name="actions" /></div>',
  }),
  RSkeletonBlock: defineComponent({ template: "<div />" }),
}));

// Captures the kind cluster so the "virtual option is gone" assertion
// reads the real toolbar payload instead of rendered markup.
const segmentFilterIds = ref<string[]>([]);
vi.mock("@/components/Gallery/GalleryToolbar.vue", () => ({
  default: defineComponent({
    props: { segmentFilters: { type: Array, default: () => [] } },
    setup(props, { slots }) {
      const filters = props.segmentFilters as {
        key: string;
        items: { id: string }[];
      }[];
      segmentFilterIds.value = (
        filters.find((f) => f.key === "kind")?.items ?? []
      ).map((i) => i.id);
      return () => h("div", { class: "toolbar" }, slots.leadingActions?.());
    },
  }),
}));

vi.mock("@/components/Collections/CollectionListHeader.vue", () => ({
  default: defineComponent({ template: "<div />" }),
}));

vi.mock("@/components/Collections/CollectionListRow.vue", () => ({
  default: defineComponent({
    props: { name: { type: String, default: "" } },
    template: '<div class="coll-row">{{ name }}</div>',
  }),
}));

vi.mock("@/components/Collections/CollectionTile.vue", () => ({
  default: defineComponent({
    props: { name: { type: String, default: "" } },
    template: '<div class="coll-tile">{{ name }}</div>',
  }),
}));

vi.mock("@/components/shared/IndexShell.vue", () => ({
  default: defineComponent({
    template:
      '<main><slot name="header" /><slot name="toolbar" /><slot name="listHeader" /><slot name="listRows" /><slot /></main>',
  }),
}));

vi.mock("@/components/shared/PageHeader.vue", () => ({
  default: defineComponent({
    props: {
      title: { type: String, default: "" },
      count: { type: Number, default: 0 },
    },
    template: "<header>{{ title }} {{ count }}<slot /></header>",
  }),
}));

vi.mock("@/components/Dialogs/CreateCollectionDialog.vue", () => ({
  default: defineComponent({
    props: { modelValue: { type: Boolean, default: false } },
    template: '<div data-create-dialog :data-open="modelValue" />',
  }),
}));

vi.mock("@/composables/useCan", () => ({
  useCan: () => ref(true),
}));

vi.mock("@/composables/useGalleryMode", () => ({
  useGalleryMode: () => ({ groupBy: ref("none"), layout: ref("grid") }),
}));

vi.mock("@/composables/useGalleryViewModeUrl", () => ({
  useGalleryViewModeUrl: vi.fn(),
}));

vi.mock("@/composables/useTileSearchUrl", () => ({
  useTileSearchUrl: () => ref(searchState.term),
}));

vi.mock("@/composables/useWebpSupport", () => ({
  useWebpSupport: () => ({ toWebp: (url: string) => url }),
}));

vi.mock("@/composables/useGridNav", () => ({
  useGridNav: vi.fn(),
}));

// Live ref rather than a per-call snapshot, so a test can flip the
// preference after mount the way the settings toggle does.
const showVirtualCollections = ref(false);
vi.mock("@/composables/useUISettings", () => ({
  useUISettings: () => ({
    showVirtualCollections,
    virtualCollectionType: ref("collection"),
  }),
}));

function collection(id: number, name: string): Collection {
  return collectionFixture({ id, name, rom_count: 3, is_public: true });
}

function smart(id: number, name: string): SmartCollection {
  return { id, name, rom_count: 2, is_public: true } as SmartCollection;
}

function virtual(id: string, name: string): VirtualCollection {
  return { id, name, rom_count: 5 } as VirtualCollection;
}

function seed() {
  const collections = storeCollections();
  collections.allCollections = [collection(1, "Favourites")];
  collections.smartCollections = [smart(2, "Recently Added")];
  collections.virtualCollections = [virtual("nintendo", "Nintendo")];
  return collections;
}

describe("CollectionsIndex", () => {
  beforeEach(() => {
    routeState.query = {};
    routerState.replace = vi.fn();
    searchState.term = "";
    showVirtualCollections.value = false;
    segmentFilterIds.value = [];
  });

  it("hides virtual collections when the setting is off", () => {
    seed();

    const wrapper = mount(CollectionsIndex);

    expect(wrapper.text()).toContain("Favourites");
    expect(wrapper.text()).toContain("Recently Added");
    expect(wrapper.text()).not.toContain("Nintendo");
    expect(wrapper.text()).toContain("common.collections 2");
  });

  it("opens collection creation from the toolbar", async () => {
    const collections = storeCollections();
    collections.allCollections = [];
    collections.smartCollections = [];
    collections.virtualCollections = [];
    vi.spyOn(collections, "fetchCollections").mockResolvedValue([]);
    vi.spyOn(collections, "fetchSmartCollections").mockResolvedValue([]);

    const wrapper = mount(CollectionsIndex);

    expect(wrapper.findAll("button")).toHaveLength(1);
    expect(wrapper.find("[data-create-dialog]")?.attributes("data-open")).toBe(
      "false",
    );

    await wrapper.find(".toolbar button").trigger("click");

    expect(wrapper.find("[data-create-dialog]")?.attributes("data-open")).toBe(
      "true",
    );
  });

  it("shows virtual collections when the setting is on", () => {
    showVirtualCollections.value = true;
    seed();

    const wrapper = mount(CollectionsIndex);

    expect(wrapper.text()).toContain("Nintendo");
    expect(wrapper.text()).toContain("common.collections 3");
  });

  it("skips the virtual fetch on mount when the setting is off", () => {
    const collections = seed();
    collections.virtualCollections = [];
    const fetchVirtual = vi
      .spyOn(collections, "fetchVirtualCollections")
      .mockResolvedValue([]);

    mount(CollectionsIndex);

    expect(fetchVirtual).not.toHaveBeenCalled();
  });

  it("fetches virtual collections on mount when the setting is on", () => {
    showVirtualCollections.value = true;
    const collections = seed();
    collections.virtualCollections = [];
    const fetchVirtual = vi
      .spyOn(collections, "fetchVirtualCollections")
      .mockResolvedValue([]);

    mount(CollectionsIndex);

    expect(fetchVirtual).toHaveBeenCalledWith("collection");
  });

  it("drops the virtual option from the kind filter when the setting is off", () => {
    seed();

    mount(CollectionsIndex);

    expect(segmentFilterIds.value).toEqual(["all", "regular", "smart"]);
  });

  it("keeps the virtual option in the kind filter when the setting is on", () => {
    showVirtualCollections.value = true;
    seed();

    mount(CollectionsIndex);

    expect(segmentFilterIds.value).toEqual([
      "all",
      "regular",
      "smart",
      "virtual",
    ]);
  });

  it("falls back to all when ?kind=virtual arrives with the setting off", async () => {
    routeState.query = { kind: "virtual" };
    seed();

    const wrapper = mount(CollectionsIndex);
    await flushPromises();

    expect(wrapper.text()).toContain("Favourites");
    expect(wrapper.text()).toContain("Recently Added");
    expect(wrapper.text()).not.toContain("Nintendo");
    expect(routerState.replace).toHaveBeenCalledWith({
      path: "/collections",
      query: {},
    });
  });

  it("drops ?kind=virtual when the setting is turned off after mount", async () => {
    showVirtualCollections.value = true;
    routeState.query = { kind: "virtual" };
    seed();

    const wrapper = mount(CollectionsIndex);
    await flushPromises();
    expect(wrapper.text()).toContain("Nintendo");
    expect(routerState.replace).not.toHaveBeenCalled();

    showVirtualCollections.value = false;
    await flushPromises();

    expect(wrapper.text()).not.toContain("Nintendo");
    expect(wrapper.text()).toContain("Favourites");
    expect(routerState.replace).toHaveBeenCalledWith({
      path: "/collections",
      query: {},
    });
  });

  it("honors ?kind=virtual when the setting is on", () => {
    showVirtualCollections.value = true;
    routeState.query = { kind: "virtual" };
    seed();

    const wrapper = mount(CollectionsIndex);

    expect(wrapper.text()).toContain("Nintendo");
    expect(wrapper.text()).not.toContain("Favourites");
  });
});
