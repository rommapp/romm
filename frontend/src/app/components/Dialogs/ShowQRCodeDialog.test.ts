import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import mitt, { type Emitter } from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DetailedRom, SimpleRom } from "@/app/stores/roms";
import type { Events } from "@/app/types/emitter";
import {
  detailedRomFixture,
  romFileFixture,
  romFixture,
} from "@/app/utils/rom.fixtures";
import ShowQRCodeDialog from "./ShowQRCodeDialog.vue";

// Each encode waits for releaseQR() so a test can look between the link
// changing and the new image arriving.
const { toDataURL, releaseQR } = vi.hoisted(() => {
  let pending: Array<() => void> = [];
  return {
    toDataURL: vi.fn(
      (text: string) =>
        new Promise<string>((resolve) =>
          pending.push(() => resolve(`qr:${text}`)),
        ),
    ),
    releaseQR: () => {
      pending.forEach((resolve) => resolve());
      pending = [];
    },
  };
});

const { getRom, probeFormatDownload } = vi.hoisted(() => ({
  getRom: vi.fn(),
  probeFormatDownload: vi.fn(),
}));

vi.mock("vue-i18n");

vi.mock("qrcode", () => ({ default: { toDataURL } }));

vi.mock("@/app/services/api/rom", () => ({
  default: { getRom, probeFormatDownload },
}));

const CIA_PATH = "/api/roms/1/content/Game.cci?file_ids=7&format=cia";
const CIA_LINK = `${window.location.origin}${CIA_PATH}`;

const RDialogStub = {
  name: "RDialog",
  props: { modelValue: { type: Boolean, default: false } },
  emits: ["close"],
  template: '<div v-if="modelValue"><slot name="content" /></div>',
};

function cciRom(): DetailedRom {
  return detailedRomFixture({
    id: 1,
    platform_slug: "3ds",
    fs_name: "Game.cci",
    fs_extension: "cci",
    has_file_on_disk: true,
    files: [romFileFixture({ id: 7, file_name: "Game.cci" })],
    download_formats: ["cia", "z3ds"],
  });
}

function galleryCci(): SimpleRom {
  return romFixture({
    id: 1,
    platform_slug: "3ds",
    fs_name: "Game.cci",
    fs_extension: "cci",
    has_file_on_disk: true,
  });
}

function mountDialog(): { wrapper: VueWrapper; emitter: Emitter<Events> } {
  const emitter = mitt<Events>();
  const wrapper = mount(ShowQRCodeDialog, {
    global: {
      provide: { emitter },
      stubs: { RDialog: RDialogStub },
    },
  });
  return { wrapper, emitter };
}

beforeEach(() => {
  getRom.mockReset();
  probeFormatDownload.mockReset();
});

describe("ShowQRCodeDialog", () => {
  it("encodes the ROM's download link", async () => {
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", romFixture({ id: 1 }));
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(
      `qr:${window.location.origin}/api/roms/1/content/Game`,
    );
  });

  it("never shows the previous ROM's code while the next one encodes", async () => {
    const { wrapper, emitter } = mountDialog();
    emitter.emit("showQRCodeDialog", romFixture({ id: 1 }));
    await flushPromises();
    releaseQR();
    await flushPromises();

    emitter.emit("showQRCodeDialog", romFixture({ id: 2 }));
    await flushPromises();
    expect(wrapper.find(".r-qr__code").exists()).toBe(false);

    releaseQR();
    await flushPromises();
    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(
      `qr:${window.location.origin}/api/roms/2/content/Game`,
    );
  });

  it("waits for the CIA before it shows a detailed .cci's code", async () => {
    vi.useFakeTimers();
    probeFormatDownload
      .mockResolvedValueOnce({ status: 202, retryAfterSeconds: 5 })
      .mockResolvedValueOnce({ status: 206, retryAfterSeconds: null });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", cciRom());
    await vi.advanceTimersByTimeAsync(0);
    expect(wrapper.find(".r-qr__code").exists()).toBe(false);

    await vi.advanceTimersByTimeAsync(5000);
    releaseQR();
    await vi.advanceTimersByTimeAsync(0);

    expect(probeFormatDownload).toHaveBeenCalledTimes(2);
    expect(probeFormatDownload).toHaveBeenNthCalledWith(1, CIA_PATH);
    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(`qr:${CIA_LINK}`);
  });

  it("shows a detailed rom's raw link at once when no CIA is listed", async () => {
    const { wrapper, emitter } = mountDialog();

    emitter.emit(
      "showQRCodeDialog",
      detailedRomFixture({
        id: 1,
        platform_slug: "psp",
        fs_name: "Game.iso",
        fs_extension: "iso",
        has_file_on_disk: true,
        files: [romFileFixture({ id: 7, file_name: "Game.iso" })],
        download_formats: ["cso", "iso", "zso"],
      }),
    );
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(
      `qr:${window.location.origin}/api/roms/1/content/Game.iso`,
    );
    expect(getRom).not.toHaveBeenCalled();
    expect(probeFormatDownload).not.toHaveBeenCalled();
  });

  it("loads a gallery .cci's details before it waits for the CIA", async () => {
    getRom.mockResolvedValue({ data: cciRom() });
    probeFormatDownload.mockResolvedValue({
      status: 206,
      retryAfterSeconds: null,
    });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", galleryCci());
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(getRom).toHaveBeenCalledWith({ romId: 1 });
    expect(probeFormatDownload).toHaveBeenCalledWith(CIA_PATH);
    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(`qr:${CIA_LINK}`);
  });

  it("loads a gallery .3ds's details and serves the CIA too", async () => {
    getRom.mockResolvedValue({ data: cciRom() });
    probeFormatDownload.mockResolvedValue({
      status: 206,
      retryAfterSeconds: null,
    });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", {
      ...galleryCci(),
      fs_name: "Game.3ds",
      fs_extension: "3ds",
    });
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(`qr:${CIA_LINK}`);
  });

  it.each(["3ds", "cci"])(
    "shows the error for a gallery .%s rom when its details list no CIA",
    async (extension) => {
      const details = {
        ...cciRom(),
        fs_name: `Game.${extension}`,
        fs_extension: extension,
        download_formats: [],
      };
      getRom.mockResolvedValue({ data: details });
      const { wrapper, emitter } = mountDialog();

      emitter.emit("showQRCodeDialog", {
        ...galleryCci(),
        fs_name: `Game.${extension}`,
        fs_extension: extension,
      });
      await flushPromises();
      releaseQR();
      await flushPromises();

      expect(wrapper.find(".r-qr__code").exists()).toBe(false);
      expect(wrapper.get(".r-qr__error").text()).toContain(
        "rom.download-as-unavailable",
      );
      expect(toDataURL).not.toHaveBeenCalled();
      expect(probeFormatDownload).not.toHaveBeenCalled();
    },
  );

  it("links a folder's .cia, not the .3ds beside it", async () => {
    const { wrapper, emitter } = mountDialog();

    emitter.emit(
      "showQRCodeDialog",
      detailedRomFixture({
        id: 1,
        platform_slug: "3ds",
        fs_name: "Game",
        fs_extension: "",
        has_file_on_disk: true,
        files: [
          romFileFixture({ id: 7, file_name: "Game.3ds" }),
          romFileFixture({ id: 8, file_name: "Update.cia" }),
        ],
        download_formats: [],
      }),
    );
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(wrapper.get(".r-qr__code").attributes("src")).toContain(
      "file_ids=8",
    );
  });

  it.each(["3ds", "cci"])(
    "links the .cia in a folder named like a .%s",
    async (extension) => {
      const { wrapper, emitter } = mountDialog();

      emitter.emit(
        "showQRCodeDialog",
        detailedRomFixture({
          id: 1,
          platform_slug: "3ds",
          fs_name: `Game.${extension}`,
          fs_extension: extension,
          has_file_on_disk: true,
          has_simple_single_file: false,
          has_nested_single_file: true,
          files: [romFileFixture({ id: 8, file_name: "Game.cia" })],
          download_formats: ["cci", "z3ds"],
        }),
      );
      await flushPromises();
      releaseQR();
      await flushPromises();

      expect(wrapper.get(".r-qr__code").attributes("src")).toBe(
        `qr:${window.location.origin}/api/roms/1/content/Game.cia?file_ids=8`,
      );
    },
  );

  it("loads the details again when the first request failed", async () => {
    getRom
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ data: cciRom() });
    probeFormatDownload.mockResolvedValue({
      status: 206,
      retryAfterSeconds: null,
    });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", galleryCci());
    await flushPromises();
    expect(wrapper.find(".r-qr__code").exists()).toBe(false);

    await wrapper.get(".r-qr__error button").trigger("click");
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(getRom).toHaveBeenCalledTimes(2);
    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(`qr:${CIA_LINK}`);
  });

  it("starts no conversion when the dialog closes while the details load", async () => {
    const details = Promise.withResolvers<{ data: DetailedRom }>();
    getRom.mockReturnValue(details.promise);
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", galleryCci());
    await flushPromises();
    wrapper.findComponent(RDialogStub).vm.$emit("close");
    details.resolve({ data: cciRom() });
    await flushPromises();

    expect(probeFormatDownload).not.toHaveBeenCalled();
  });

  it("ignores details that fail after another ROM opened", async () => {
    const details = Promise.withResolvers<{ data: DetailedRom }>();
    getRom.mockReturnValue(details.promise);
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", galleryCci());
    await flushPromises();
    emitter.emit("showQRCodeDialog", romFixture({ id: 2 }));
    details.reject(new Error("offline"));
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(wrapper.find(".r-qr__error").exists()).toBe(false);
    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(
      `qr:${window.location.origin}/api/roms/2/content/Game`,
    );
  });

  it.each(["cia", "nds", "dsi"])(
    "shows a gallery .%s rom's raw link without any request",
    async (extension) => {
      const { wrapper, emitter } = mountDialog();

      emitter.emit(
        "showQRCodeDialog",
        romFixture({
          id: 1,
          fs_name: `Game.${extension}`,
          fs_extension: extension,
        }),
      );
      await flushPromises();
      releaseQR();
      await flushPromises();

      expect(wrapper.get(".r-qr__code").attributes("src")).toBe(
        `qr:${window.location.origin}/api/roms/1/content/Game.${extension}`,
      );
      expect(getRom).not.toHaveBeenCalled();
      expect(probeFormatDownload).not.toHaveBeenCalled();
    },
  );

  it("shows a waiting message while the CIA converts", async () => {
    vi.useFakeTimers();
    probeFormatDownload.mockResolvedValue({
      status: 202,
      retryAfterSeconds: 5,
    });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", cciRom());
    await vi.advanceTimersByTimeAsync(0);

    expect(wrapper.get(".r-qr__waiting").text()).toContain("rom.qr-converting");
    expect(wrapper.find(".r-qr__code").exists()).toBe(false);
  });

  it("offers Try again when the CIA cannot be served, then probes again", async () => {
    probeFormatDownload
      .mockResolvedValueOnce({ status: 406, retryAfterSeconds: null })
      .mockResolvedValueOnce({ status: 206, retryAfterSeconds: null });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", cciRom());
    await flushPromises();

    expect(wrapper.find(".r-qr__code").exists()).toBe(false);
    const retry = wrapper.get(".r-qr__error button");
    expect(retry.text()).toBe("common.try-again");

    await retry.trigger("click");
    await flushPromises();
    releaseQR();
    await flushPromises();

    expect(probeFormatDownload).toHaveBeenCalledTimes(2);
    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(`qr:${CIA_LINK}`);
  });

  it("shows the error when the probe request fails", async () => {
    probeFormatDownload.mockRejectedValueOnce(new Error("offline"));
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", cciRom());
    await flushPromises();

    expect(wrapper.find(".r-qr__code").exists()).toBe(false);
    const error = wrapper.get(".r-qr__error").text();
    expect(error).toContain("rom.download-as-unavailable");
    expect(error).toContain("offline");
    expect(error).toContain("common.try-again");
  });

  it("stops waiting when the dialog closes", async () => {
    vi.useFakeTimers();
    probeFormatDownload
      .mockResolvedValueOnce({ status: 202, retryAfterSeconds: 5 })
      .mockResolvedValue({ status: 206, retryAfterSeconds: null });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", cciRom());
    await vi.advanceTimersByTimeAsync(0);
    expect(probeFormatDownload).toHaveBeenCalledTimes(1);

    wrapper.findComponent(RDialogStub).vm.$emit("close");
    await vi.advanceTimersByTimeAsync(60_000);

    expect(probeFormatDownload).toHaveBeenCalledTimes(1);
    expect(toDataURL.mock.calls.map(([text]) => text)).not.toContain(CIA_LINK);
  });

  it("stops the earlier wait when another ROM opens", async () => {
    vi.useFakeTimers();
    probeFormatDownload
      .mockResolvedValueOnce({ status: 202, retryAfterSeconds: 5 })
      .mockResolvedValue({ status: 206, retryAfterSeconds: null });
    const { wrapper, emitter } = mountDialog();

    emitter.emit("showQRCodeDialog", cciRom());
    await vi.advanceTimersByTimeAsync(0);
    expect(probeFormatDownload).toHaveBeenCalledTimes(1);

    emitter.emit("showQRCodeDialog", romFixture({ id: 2 }));
    await vi.advanceTimersByTimeAsync(60_000);
    releaseQR();
    await vi.advanceTimersByTimeAsync(0);

    expect(probeFormatDownload).toHaveBeenCalledTimes(1);
    expect(wrapper.get(".r-qr__code").attributes("src")).toBe(
      `qr:${window.location.origin}/api/roms/2/content/Game`,
    );
    expect(toDataURL.mock.calls.map(([text]) => text)).not.toContain(CIA_LINK);
  });
});
