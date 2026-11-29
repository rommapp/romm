/* eslint-disable vue/one-component-per-file */
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import CreateCollectionDialog from "./CreateCollectionDialog.vue";

const {
  addRomsToCollection,
  createCollection,
  addCollection,
  updateCollection,
  snackbar,
  eventHandlers,
} = vi.hoisted(() => ({
  addRomsToCollection: vi.fn(),
  createCollection: vi.fn(),
  addCollection: vi.fn(),
  updateCollection: vi.fn(),
  snackbar: { error: vi.fn() },
  eventHandlers: {} as Record<string, (value: string) => void>,
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock("@/services/api/collection", () => ({
  default: { addRomsToCollection, createCollection },
}));

vi.mock("@/stores/collections", () => ({
  default: () => ({
    ownedCollections: [],
    addCollection,
    updateCollection,
  }),
}));

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => snackbar,
}));

vi.mock("@/composables/useEmitterEvent", () => ({
  useEmitterEvent: vi.fn((event: string, handler: (value: string) => void) => {
    eventHandlers[event] = handler;
  }),
}));

vi.mock("@/components/Collections/CollectionMosaic.vue", () => ({
  default: defineComponent({ template: "<div />" }),
}));

vi.mock("@/utils/validation", () => ({
  notBlank: () => () => true,
}));

vi.mock("@/components/shared/VisibilitySwitch.vue", () => ({
  default: defineComponent({
    props: { modelValue: { type: Boolean, default: false } },
    emits: ["update:modelValue"],
    template: "<div />",
  }),
}));

vi.mock("@/components/Settings/HiddenGamesPicker.vue", () => ({
  default: defineComponent({
    name: "HiddenGamesPicker",
    props: {
      modelValue: { type: Array, default: () => [] },
      placeholder: { type: String, default: "" },
    },
    emits: ["update:modelValue"],
    template: "<div />",
  }),
}));

vi.mock("@/lib", () => ({
  RButton: defineComponent({
    props: { disabled: { type: Boolean, default: false } },
    emits: ["click"],
    template:
      '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  }),
  RDialog: defineComponent({
    props: { modelValue: { type: Boolean, default: false } },
    emits: ["update:modelValue", "close"],
    template:
      '<section v-if="modelValue"><slot name="header" /><slot name="content" /><slot name="footer" /></section>',
  }),
  RForm: defineComponent({
    emits: ["submit", "update:modelValue"],
    template: "<form @submit.prevent=\"$emit('submit')\"><slot /></form>",
  }),
  RIcon: defineComponent({ template: "<i />" }),
  RTextField: defineComponent({
    props: { modelValue: { type: String, default: "" } },
    emits: ["update:modelValue"],
    template:
      '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />',
  }),
}));

describe("CreateCollectionDialog", () => {
  beforeEach(() => {
    createCollection.mockReset();
    addRomsToCollection.mockReset();
    addCollection.mockReset();
    updateCollection.mockReset();
    snackbar.error.mockReset();
    delete eventHandlers["updateUrlCover"];
  });

  it("creates a collection and closes after success", async () => {
    const collection = { id: 7, name: "Favorites", is_public: true };
    createCollection.mockResolvedValue(collection);

    const wrapper = mount(CreateCollectionDialog, {
      props: { modelValue: true },
    });

    await wrapper.find('input:not([type="file"])').setValue(" Favorites ");
    await wrapper.findAll("button").at(-1)!.trigger("click");

    expect(createCollection).toHaveBeenCalledWith({
      collection: {
        name: "Favorites",
        description: "",
        is_public: false,
        artwork: undefined,
        url_cover: null,
      },
    });
    expect(addCollection).toHaveBeenCalledWith(collection);
    expect(wrapper.emitted("update:modelValue")).toEqual([[false]]);
  });

  it("adds selected games to the new collection", async () => {
    const collection = { id: 7, name: "Favorites", is_public: false };
    createCollection.mockResolvedValue(collection);
    addRomsToCollection.mockResolvedValue({
      data: { ...collection, rom_ids: [11, 12] },
    });

    const wrapper = mount(CreateCollectionDialog, {
      props: { modelValue: true },
    });
    const picker = wrapper.findComponent({ name: "HiddenGamesPicker" });
    picker.vm.$emit("update:modelValue", [11, 12]);

    await wrapper.find('input:not([type="file"])').setValue("Favorites");
    await wrapper.findAll("button").at(-1)!.trigger("click");

    expect(addRomsToCollection).toHaveBeenCalledWith(7, [11, 12]);
    expect(addCollection).toHaveBeenCalledWith(collection);
  });

  it("includes a selected SteamGridDB cover when creating", async () => {
    const collection = { id: 7, name: "Favorites", is_public: false };
    createCollection.mockResolvedValue(collection);

    const wrapper = mount(CreateCollectionDialog, {
      props: { modelValue: true },
    });
    eventHandlers["updateUrlCover"]?.("https://cdn.example/cover-grid.jpg");

    await wrapper.find('input:not([type="file"])').setValue("Favorites");
    await wrapper.findAll("button").at(-1)!.trigger("click");

    expect(createCollection).toHaveBeenCalledWith({
      collection: {
        name: "Favorites",
        description: "",
        is_public: false,
        artwork: undefined,
        url_cover: "https://cdn.example/cover-grid.jpg",
      },
    });
  });

  it("uses the collection-specific game search placeholder", () => {
    const wrapper = mount(CreateCollectionDialog, {
      props: { modelValue: true },
    });

    expect(
      wrapper.findComponent({ name: "HiddenGamesPicker" }).props("placeholder"),
    ).toBe("collection.search-games");
  });

  it("preselects the game that opened the manage collections dialog", () => {
    const wrapper = mount(CreateCollectionDialog, {
      props: { modelValue: true, initialRomIds: [42] },
    });

    expect(
      wrapper.findComponent({ name: "HiddenGamesPicker" }).props("modelValue"),
    ).toEqual([42]);
  });
});
