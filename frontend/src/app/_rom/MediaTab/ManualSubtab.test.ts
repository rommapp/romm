import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { defineComponent, ref } from "vue";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import ManualSubtab from "./ManualSubtab.vue";

const { openUpload, openDelete } = vi.hoisted(() => ({
  openUpload: vi.fn(),
  openDelete: vi.fn(),
}));

function dialogStub(open: () => void) {
  return {
    default: defineComponent({
      setup(_props, { expose }) {
        expose({ open });
      },
      template: "<div />",
    }),
  };
}

vi.mock("vue-i18n");
vi.mock("@/app/_rom/MediaTab/ManualUploadTargetDialog.vue", () =>
  dialogStub(openUpload),
);
vi.mock("@/app/_rom/MediaTab/DeleteManualDialog.vue", () =>
  dialogStub(openDelete),
);
vi.mock("@/app/composables/useCan", () => ({ useCan: () => ref(true) }));
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ refetchRom: vi.fn() }),
}));

const RDropzone = {
  name: "RDropzone",
  emits: ["files"],
  template: "<div><slot /></div>",
};
const ComicArchivePanel = {
  name: "ComicArchivePanel",
  emits: ["delete"],
  template: "<div />",
};

function mountSubtab(rom: ReturnType<typeof detailedRomFixture>) {
  return mount(ManualSubtab, {
    props: { rom },
    global: { stubs: { RDropzone, ComicArchivePanel, FieldLockButton: true } },
  });
}

describe("ManualSubtab dialogs", () => {
  it("hands dropped files to the upload dialog", () => {
    const rom = detailedRomFixture({ has_manual: false, files: [] });
    const files = [new File(["x"], "manual.pdf")];

    mountSubtab(rom).findComponent(RDropzone).vm.$emit("files", files);

    expect(openUpload).toHaveBeenCalledExactlyOnceWith({ rom, files });
  });

  it("asks before deleting the selected manual", () => {
    const rom = detailedRomFixture({
      has_manual: true,
      path_manual: "roms/1/manual/1.cbz",
      files: [],
    });

    mountSubtab(rom).findComponent(ComicArchivePanel).vm.$emit("delete");

    expect(openDelete).toHaveBeenCalledExactlyOnceWith({
      rom,
      isPrimary: true,
      fileId: undefined,
    });
  });
});
