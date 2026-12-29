import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { DetailedRom } from "@/app/stores/roms";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import ManualUploadTargetDialog from "./ManualUploadTargetDialog.vue";

type UploadArgs = { romId: number; filesToUpload: File[] };

const { uploadManuals, uploadFiles, getRom } = vi.hoisted(() => ({
  uploadManuals: vi.fn((_args: UploadArgs) => Promise.resolve([])),
  uploadFiles: vi.fn((_rom: DetailedRom, _folder: string, _files: File[]) =>
    Promise.resolve({ uploaded: 1, failed: 0 }),
  ),
  getRom: vi.fn(() => Promise.resolve({ data: {} })),
}));

vi.mock("vue-i18n");

vi.mock("@/app/services/api/rom", () => ({
  default: { uploadManuals, getRom },
}));

vi.mock("@/app/_rom/useRomFileUpload", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/app/_rom/useRomFileUpload")>()),
  useRomFileUpload: () => ({ uploadFiles }),
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  }),
}));

vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ syncCachedRom: vi.fn() }),
}));

function rom(overrides: Partial<DetailedRom> = {}): DetailedRom {
  return detailedRomFixture({
    id: 7,
    name: "Game",
    has_simple_single_file: false,
    files: [],
    ...overrides,
  });
}

function manualFile(): NonNullable<DetailedRom["files"]>[number] {
  return {
    id: 1,
    rom_id: 7,
    file_name: "guide.pdf",
    file_path: "switch/roms/Game",
    file_size_bytes: 1024,
    full_path: "switch/roms/Game/manual/guide.pdf",
    is_top_level: false,
    missing_from_fs: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    last_modified: "2026-01-01T00:00:00Z",
    crc_hash: null,
    md5_hash: null,
    sha1_hash: null,
    ra_hash: null,
    chd_sha1_hash: null,
    archive_members: null,
    category: "manual",
  };
}

function mountDialog() {
  return mount(ManualUploadTargetDialog, {
    global: {
      stubs: {
        RDialog: {
          props: { modelValue: { type: Boolean, default: false } },
          template:
            "<div v-if='modelValue' data-test-dialog><slot name='content' /></div>",
        },
        RButton: true,
        RIcon: true,
      },
    },
  });
}

async function upload(target: DetailedRom) {
  const wrapper = mountDialog();
  wrapper.vm.open({
    rom: target,
    files: [new File(["x"], "manual.pdf")],
  });
  await flushPromises();
  return wrapper;
}

describe("ManualUploadTargetDialog", () => {
  it("sends a single-file ROM's manual to resources without asking", async () => {
    const wrapper = await upload(rom({ has_simple_single_file: true }));

    expect(uploadManuals).toHaveBeenCalledOnce();
    expect(uploadFiles).not.toHaveBeenCalled();
    expect(wrapper.find("[data-test-dialog]").exists()).toBe(false);
  });

  it("appends to the ROM folder without asking once it holds a manual", async () => {
    const target = rom({ files: [manualFile()] });
    const wrapper = await upload(target);

    expect(uploadFiles).toHaveBeenCalledWith(target, "manual", [
      expect.objectContaining({ name: "manual.pdf" }),
    ]);
    expect(uploadManuals).not.toHaveBeenCalled();
    expect(wrapper.find("[data-test-dialog]").exists()).toBe(false);
  });

  it("queues a second manual behind a running upload, even after remounting", async () => {
    let release: (() => void) | undefined;
    uploadManuals.mockImplementationOnce(
      () => new Promise<never[]>((resolve) => (release = () => resolve([]))),
    );

    const first = mountDialog();
    const payload = (name: string) => ({
      rom: rom({ has_simple_single_file: true }),
      files: [new File(["x"], name)],
    });

    first.vm.open(payload("first.pdf"));
    await flushPromises();
    first.unmount();
    mountDialog().vm.open(payload("second.pdf"));
    await flushPromises();

    expect(uploadManuals).toHaveBeenCalledOnce();

    release?.();
    await flushPromises();

    expect(uploadManuals).toHaveBeenCalledTimes(2);
    const secondCall = uploadManuals.mock.calls[1];
    if (!secondCall) throw new Error("the queued upload never ran");
    expect(secondCall[0].filesToUpload[0]?.name).toBe("second.pdf");
  });

  it("asks when a folder ROM has no manual yet", async () => {
    const wrapper = await upload(rom());

    expect(uploadManuals).not.toHaveBeenCalled();
    expect(uploadFiles).not.toHaveBeenCalled();
    expect(wrapper.find("[data-test-dialog]").exists()).toBe(true);
  });
});
