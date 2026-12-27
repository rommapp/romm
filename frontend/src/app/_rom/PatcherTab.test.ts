import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DetailedRomSchema, RomArchiveMember } from "@/__generated__";
import { detailedRomFixture, romFileFixture } from "@/app/utils/rom.fixtures";
import PatcherTab from "./PatcherTab.vue";

const { post } = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock("vue-i18n");
vi.mock("pinia", async (importOriginal) => ({
  ...(await importOriginal<typeof import("pinia")>()),
  storeToRefs: (store: object) => store,
}));
vi.mock("@/app/services/api", () => ({ default: { post } }));
vi.mock("@/app/services/api/rom", () => ({
  default: { uploadRoms: vi.fn() },
}));
vi.mock("@/app/services/socket", () => ({
  default: { connected: true, connect: vi.fn(), emit: vi.fn() },
}));
vi.mock("@/app/stores/heartbeat", () => ({
  default: () => ({
    getEnabledMetadataOptions: () => [],
    value: {
      ROM_PATCHER: {
        SUPPORTED_EXTENSIONS: [".bps", ".ips"],
        ARCHIVE_EXTENSIONS: [".zip"],
      },
    },
  }),
}));
vi.mock("@/app/stores/platforms", () => ({
  default: () => ({ filteredPlatforms: { value: [] } }),
}));
vi.mock("@/app/stores/scanning", () => ({
  default: () => ({ setScanning: vi.fn() }),
}));
vi.mock("@/app/stores/upload", () => ({
  default: () => ({ reset: vi.fn() }),
}));
vi.mock("@/app/composables/useCan", async () => {
  const { ref } = await import("vue");
  return { useCan: () => ref(false) };
});
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: vi.fn(), warning: vi.fn() }),
}));

const RSelect = {
  props: {
    modelValue: { type: [String, Object], default: "" },
    items: { type: Array, default: () => [] },
  },
  emits: ["update:modelValue"],
  template: `<select :value="modelValue" @change="$emit('update:modelValue', $event.target.value)"><option v-for="item in items" :key="item.name" :value="item.name">{{ item.name }}</option></select>`,
};
const RButton = {
  props: { disabled: { type: Boolean, default: false } },
  emits: ["click"],
  template: `<button :disabled="disabled" @click="$emit('click')"><slot /></button>`,
};

const APPLY = 'button[prepend-icon="mdi-file-cog"]';

const archiveMembers: RomArchiveMember[] = [
  {
    name: "docs/readme.txt",
    size: 10,
    crc_hash: "",
    md5_hash: "",
    sha1_hash: "",
  },
  {
    name: "roms/Super Metroid.sfc",
    size: 90,
    crc_hash: "",
    md5_hash: "",
    sha1_hash: "",
  },
];

function rom(): DetailedRomSchema {
  return detailedRomFixture({
    id: 1,
    name: "Super Metroid",
    fs_name: "Super Metroid.zip",
    platform_id: 2,
    platform_slug: "snes",
    platform_fs_slug: "snes",
    platform_display_name: "Super Nintendo Entertainment System",
    missing_from_fs: false,
    files: [
      romFileFixture({
        id: 10,
        category: "game",
        file_name: "Super Metroid.zip",
        file_size_bytes: 100,
        archive_members: archiveMembers,
      }),
      romFileFixture({
        id: 11,
        category: "patch",
        file_name: "translation.bps",
        file_size_bytes: 10,
        archive_members: null,
      }),
    ],
  });
}

describe("PatcherTab", () => {
  beforeEach(() => {
    post.mockResolvedValue({ data: new Blob(["patched"]), headers: {} });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  });

  function mountTab() {
    return mount(PatcherTab, {
      props: { rom: rom() },
      global: {
        stubs: {
          RAlert: true,
          RButton,
          RCheckbox: true,
          RDropzone: true,
          RExpandTransition: { template: "<div><slot /></div>" },
          RIcon: true,
          PlatformIcon: true,
          RSelect,
          RTextField: true,
          RTooltip: true,
          MissingFSBadge: true,
          PlatformSelect: true,
        },
      },
    });
  }

  it("sends the selected ZIP member when applying a patch", async () => {
    const wrapper = mountTab();

    const applyButton = wrapper.get(APPLY);
    expect(applyButton.attributes("disabled")).toBeDefined();

    await wrapper.get("select").setValue("roms/Super Metroid.sfc");
    expect(applyButton.attributes("disabled")).toBeUndefined();
    await applyButton.trigger("click");
    await flushPromises();

    const request = post.mock.calls[0]!;
    expect(request[0]).toBe("/roms/10/patch");
    expect((request[1] as FormData).get("patch_file_id")).toBe("11");
    expect((request[1] as FormData).get("archive_member_name")).toBe(
      "roms/Super Metroid.sfc",
    );
  });

  it("keeps an uploaded patch and a bundled one mutually exclusive", async () => {
    const wrapper = mountTab();
    await wrapper.get("select").setValue("roms/Super Metroid.sfc");
    const upload = new File(["ips"], "hack.ips");

    wrapper.findComponent({ name: "RDropzone" }).vm.$emit("files", [upload]);
    await wrapper.vm.$nextTick();
    expect(wrapper.find(".r-patch__uploaded").exists()).toBe(true);
    await wrapper.get(APPLY).trigger("click");
    await flushPromises();

    const uploadForm = post.mock.calls[0]![1] as FormData;
    expect(uploadForm.get("patch_file")).toBeInstanceOf(File);
    expect(uploadForm.get("patch_file_id")).toBeNull();

    const bundled = rom().files[1];
    wrapper
      .findAllComponents(RSelect)[1]!
      .vm.$emit("update:modelValue", bundled);
    await wrapper.vm.$nextTick();
    expect(wrapper.find(".r-patch__uploaded").exists()).toBe(false);
    await wrapper.get(APPLY).trigger("click");
    await flushPromises();

    const bundledForm = post.mock.calls[1]![1] as FormData;
    expect(bundledForm.get("patch_file")).toBeNull();
    expect(bundledForm.get("patch_file_id")).toBe("11");
  });
});
