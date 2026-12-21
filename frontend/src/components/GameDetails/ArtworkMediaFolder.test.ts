import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { detailedRomFixture } from "@/utils/rom.fixtures";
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
vi.mock("@/composables/useConfirm", () => ({ useConfirm: () => confirm }));
vi.mock("@/composables/useRomSync", () => ({
  useRomSync: () => ({ syncCachedRom }),
}));
vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: vi.fn(), error: vi.fn() }),
}));
vi.mock("@/services/api/rom", () => ({
  default: { uploadRomMedia, removeRomMedia },
}));

const stubs = {
  RList: { template: `<ul><slot /></ul>` },
  RListItem: {
    props: { title: String, subtitle: String },
    template: `<li :data-title="title"><span class="subtitle">{{ subtitle }}</span><slot name="append" /></li>`,
  },
  RButton: { template: `<button><slot /></button>` },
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

function row(wrapper: ReturnType<typeof mountFolder>, title: string) {
  return wrapper.find(`li[data-title="${title}"]`);
}

describe("ArtworkMediaFolder", () => {
  it("tells a folder file from scraped art and offers removal only for the file", () => {
    const wrapper = mountFolder();

    expect(row(wrapper, "Bezel").find(".subtitle").text()).toBe(
      "rom.media-source-custom",
    );
    expect(row(wrapper, "Logo").find(".subtitle").text()).toBe(
      "rom.media-source-scraped",
    );
    expect(row(wrapper, "Marquee").find(".subtitle").text()).toBe(
      "rom.media-source-none",
    );
    expect(row(wrapper, "Bezel").findAll("button")).toHaveLength(2);
    expect(row(wrapper, "Logo").findAll("button")).toHaveLength(1);
  });

  it("uploads the chosen file for the row's type and syncs the returned rom", async () => {
    const updated = detailedRomFixture({ id: 7 });
    uploadRomMedia.mockResolvedValue({ data: updated });
    const wrapper = mountFolder();

    await row(wrapper, "Logo").find("button").trigger("click");
    const input = wrapper.find<HTMLInputElement>('input[type="file"]');
    const file = new File(["x"], "logo.png", { type: "image/png" });
    Object.defineProperty(input.element, "files", { value: [file] });
    await input.trigger("change");
    await flushPromises();

    expect(uploadRomMedia).toHaveBeenCalledWith({
      romId: 7,
      mediaType: "logo",
      file,
    });
    expect(syncCachedRom).toHaveBeenCalledWith(updated);
  });

  it("removes the folder file only once the user confirms", async () => {
    removeRomMedia.mockResolvedValue({ data: rom });
    const wrapper = mountFolder();
    const removeButton = row(wrapper, "Bezel").findAll("button")[1]!;

    confirm.mockResolvedValueOnce(false);
    await removeButton.trigger("click");
    await flushPromises();
    expect(removeRomMedia).not.toHaveBeenCalled();

    confirm.mockResolvedValueOnce(true);
    await removeButton.trigger("click");
    await flushPromises();
    expect(removeRomMedia).toHaveBeenCalledWith({
      romId: 7,
      mediaType: "bezel",
    });
    expect(syncCachedRom).toHaveBeenCalledWith(rom);
  });
});
