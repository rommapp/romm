import { beforeEach, describe, expect, it, vi } from "vitest";
import { effectScope } from "vue";
import storeUpload from "@/app/stores/upload";
import { runInScope } from "@/app/test-utils/effectScope";
import { ROM_UPLOAD_FOLDERS, useRomFileUpload } from "./index";

const { uploadRoms, refetchRom, confirmFn, snackbar } = vi.hoisted(() => ({
  uploadRoms: vi.fn(),
  refetchRom: vi.fn(),
  confirmFn: vi.fn(),
  snackbar: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}));

vi.mock("vue-i18n");
vi.mock("@/app/services/api/rom", () => ({
  default: { uploadRoms },
}));
vi.mock("@/app/composables/useConfirm", () => ({
  useConfirm: () => confirmFn,
}));
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ refetchRom }),
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => snackbar,
}));

const folderRom = { id: 1, platform_id: 7, has_simple_single_file: false };
const singleFileRom = { ...folderRom, has_simple_single_file: true };
const files = [new File(["x"], "track.mp3")];
const exists = { isAxiosError: true, response: { status: 409 } };

describe("useRomFileUpload", () => {
  beforeEach(() => {
    uploadRoms.mockResolvedValue([{ status: "fulfilled", value: null }]);
    confirmFn.mockResolvedValue(true);
  });

  it("uploads into the folder, reports and refetches the rom", async () => {
    const { uploadFiles } = runInScope(() => useRomFileUpload());

    const outcome = await uploadFiles(
      folderRom,
      ROM_UPLOAD_FOLDERS.soundtrack,
      files,
    );

    expect(outcome).toEqual({ uploaded: 1, failed: 0 });
    expect(uploadRoms).toHaveBeenCalledWith({
      platformId: 7,
      romId: 1,
      folder: "soundtrack",
      filesToUpload: files,
    });
    expect(confirmFn).not.toHaveBeenCalled();
    expect(snackbar.success).toHaveBeenCalledWith(
      'rom.files-uploaded-n:1:{"named":{"n":1}}',
      expect.anything(),
    );
    expect(refetchRom).toHaveBeenCalledWith(1);
  });

  it("asks before promoting a single-file rom and respects a no", async () => {
    confirmFn.mockResolvedValue(false);
    const { uploadFiles } = runInScope(() => useRomFileUpload());

    const outcome = await uploadFiles(singleFileRom, "", files);

    expect(outcome).toEqual({ uploaded: 0, failed: 0 });
    expect(confirmFn).toHaveBeenCalledWith(
      expect.objectContaining({ tone: "warning" }),
    );
    expect(uploadRoms).not.toHaveBeenCalled();
  });

  it("asks before replacing an existing file and retries with overwrite", async () => {
    const both = [new File(["x"], "track.mp3"), new File(["y"], "b.mp3")];
    uploadRoms
      .mockResolvedValueOnce([
        { status: "fulfilled", value: null },
        { status: "rejected", reason: exists },
      ])
      .mockResolvedValueOnce([{ status: "fulfilled", value: null }]);
    const { uploadFiles } = runInScope(() => useRomFileUpload());

    const outcome = await uploadFiles(folderRom, "soundtrack", both);

    expect(outcome).toEqual({ uploaded: 2, failed: 0 });
    expect(confirmFn).toHaveBeenCalledWith(
      expect.objectContaining({
        title: 'rom.upload-overwrite-title:1:{"named":{"n":1}}',
        confirmText: "common.overwrite",
        tone: "danger",
      }),
    );
    expect(uploadRoms).toHaveBeenLastCalledWith(
      expect.objectContaining({ filesToUpload: [both[1]], overwrite: true }),
    );
    expect(snackbar.error).not.toHaveBeenCalled();
    expect(refetchRom).toHaveBeenCalledWith(1);
  });

  it("drops a file the user declines to overwrite without complaint", async () => {
    uploadRoms.mockResolvedValue([{ status: "rejected", reason: exists }]);
    confirmFn.mockResolvedValue(false);
    const { uploadFiles } = runInScope(() => useRomFileUpload());

    const outcome = await uploadFiles(folderRom, "soundtrack", files);

    expect(outcome).toEqual({ uploaded: 0, failed: 0 });
    expect(uploadRoms).toHaveBeenCalledOnce();
    expect(snackbar.error).not.toHaveBeenCalled();
    expect(snackbar.warning).not.toHaveBeenCalled();
    expect(refetchRom).not.toHaveBeenCalled();
  });

  it("explains a rejected file and keeps the failed entry in the upload toast", async () => {
    uploadRoms.mockResolvedValue([
      {
        status: "rejected",
        reason: { isAxiosError: true, response: { status: 400 } },
      },
    ]);
    const uploadStore = storeUpload();
    uploadStore.start("track.mp3");
    const { uploadFiles } = runInScope(() => useRomFileUpload());

    const outcome = await uploadFiles(folderRom, "soundtrack", files);

    expect(outcome).toEqual({ uploaded: 0, failed: 1 });
    expect(snackbar.error).toHaveBeenCalledWith(
      'rom.upload-file-rejected:{"name":"track.mp3"}',
    );
    expect(snackbar.warning).toHaveBeenCalledWith(
      "rom.no-files-uploaded",
      expect.anything(),
    );
    expect(refetchRom).not.toHaveBeenCalled();
    expect(uploadStore.files).toHaveLength(1);
  });

  it("refetches the rom when the tab closes mid-upload", async () => {
    const scope = effectScope();
    const { uploadFiles } = scope.run(() => useRomFileUpload())!;

    const pending = uploadFiles(folderRom, "manual", files);
    scope.stop();
    await pending;

    expect(refetchRom).toHaveBeenCalledWith(1);
  });

  it("tracks in-flight uploads", async () => {
    let release: (() => void) | undefined;
    uploadRoms.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = () => resolve([{ status: "fulfilled", value: null }]);
        }),
    );
    const { uploading, uploadFiles } = runInScope(() => useRomFileUpload());

    const pending = uploadFiles(folderRom, "", files);
    expect(uploading.value).toBe(true);

    release?.();
    await pending;
    expect(uploading.value).toBe(false);
  });
});
