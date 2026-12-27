import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import ArtworkMediaFolder from "./ArtworkMediaFolder.vue";

vi.mock("vue-i18n");

const { confirm, syncCachedRom, uploadRomMedia, removeRomMedia } = vi.hoisted(
  () => ({
    confirm: vi.fn(),
    syncCachedRom: vi.fn(),
    uploadRomMedia: vi.fn(),
    removeRomMedia: vi.fn(),
  }),
);
vi.mock("@/app/composables/useConfirm", () => ({ useConfirm: () => confirm }));
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ syncCachedRom }),
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: vi.fn(), error: vi.fn() }),
}));
vi.mock("@/app/services/api/rom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/app/services/api/rom")>()),
  default: { uploadRomMedia, removeRomMedia },
}));

const stubs = {
  RDropzone: {
    props: { title: String, accept: String },
    emits: ["files"],
    template: `<div class="tile" :data-title="title" :data-accept="accept" />`,
  },
};

const rom = detailedRomFixture({
  id: 7,
  resolved_artwork: [
    { slot: "bezel", url: "/api/roms/7/media/bezel?ts=1", is_override: true },
    { slot: "logo", url: "/assets/romm/resources/logo.png" },
  ],
});

function mountFolder() {
  return mount(ArtworkMediaFolder, { props: { rom }, global: { stubs } });
}

const png = () => new File(["x"], "art.png", { type: "image/png" });

describe("ArtworkMediaFolder", () => {
  it("offers a drop tile only for the slots nothing fills", () => {
    const titles = mountFolder()
      .findAll(".tile")
      .map((tile) => tile.attributes("data-title"));

    expect(titles).toHaveLength(11);
    expect(titles).toContain("Marquee");
    expect(titles).not.toContain("Bezel");
    expect(titles).not.toContain("Logo");
  });

  it("takes videos only on the video tile", () => {
    const wrapper = mountFolder();

    expect(
      wrapper.find('.tile[data-title="Video"]').attributes("data-accept"),
    ).toBe("video/*");
    expect(
      wrapper.find('.tile[data-title="Marquee"]').attributes("data-accept"),
    ).toBe("image/*");
  });

  it("uploads a file dropped on a tile as that slot and syncs the returned rom", async () => {
    const updated = detailedRomFixture({ id: 7 });
    uploadRomMedia.mockResolvedValue({ data: updated });
    const wrapper = mountFolder();
    const file = png();

    wrapper
      .findComponent<typeof stubs.RDropzone>('.tile[data-title="Marquee"]')
      .vm.$emit("files", [file]);
    await flushPromises();

    expect(uploadRomMedia).toHaveBeenCalledWith({
      romId: 7,
      mediaType: "marquee",
      file,
    });
    expect(syncCachedRom).toHaveBeenCalledWith(updated);
  });

  it("replaces a filled slot with the file the user picks", async () => {
    uploadRomMedia.mockResolvedValue({ data: rom });
    const wrapper = mountFolder();
    const file = png();

    wrapper.vm.replace("bezel");
    await flushPromises();
    const input = wrapper.find<HTMLInputElement>('input[type="file"]');
    Object.defineProperty(input.element, "files", { value: [file] });
    await input.trigger("change");
    await flushPromises();

    expect(uploadRomMedia).toHaveBeenCalledWith({
      romId: 7,
      mediaType: "bezel",
      file,
    });
  });

  it("removes a folder file only once the user confirms", async () => {
    removeRomMedia.mockResolvedValue({ data: rom });
    const wrapper = mountFolder();

    confirm.mockResolvedValueOnce(false);
    await wrapper.vm.remove("bezel");
    expect(removeRomMedia).not.toHaveBeenCalled();

    confirm.mockResolvedValueOnce(true);
    await wrapper.vm.remove("bezel");
    expect(removeRomMedia).toHaveBeenCalledWith({
      romId: 7,
      mediaType: "bezel",
    });
    expect(syncCachedRom).toHaveBeenCalledWith(rom);
  });
});
