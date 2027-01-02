import { beforeEach, describe, expect, it, vi } from "vitest";
import romApi from "@/app/services/api/rom";
import { waitForFormatDownload } from "./waitForFormatDownload";

vi.mock("@/app/services/api/rom", () => ({
  default: { probeFormatDownload: vi.fn() },
}));

const probeFormatDownload = vi.mocked(romApi.probeFormatDownload);
const HREF = "/api/roms/1/content/Game.cci?file_ids=7&format=cia";

beforeEach(() => {
  probeFormatDownload.mockReset();
  vi.useFakeTimers();
});

describe("waitForFormatDownload", () => {
  it.each([200, 206])(
    "resolves true at once when the server answers %i",
    async (status) => {
      probeFormatDownload.mockResolvedValueOnce({
        status,
        retryAfterSeconds: null,
      });
      const onConverting = vi.fn();

      await expect(waitForFormatDownload(HREF, { onConverting })).resolves.toBe(
        true,
      );

      expect(probeFormatDownload).toHaveBeenCalledOnce();
      expect(probeFormatDownload).toHaveBeenCalledWith(HREF);
      expect(onConverting).not.toHaveBeenCalled();
    },
  );

  it("calls onConverting once, then resolves true when the format is served", async () => {
    probeFormatDownload
      .mockResolvedValueOnce({ status: 202, retryAfterSeconds: 5 })
      .mockResolvedValueOnce({ status: 206, retryAfterSeconds: null });
    const onConverting = vi.fn();

    const result = waitForFormatDownload(HREF, { onConverting });
    await vi.advanceTimersByTimeAsync(0);
    expect(onConverting).toHaveBeenCalledOnce();

    await vi.advanceTimersByTimeAsync(5000);
    await expect(result).resolves.toBe(true);
    expect(probeFormatDownload).toHaveBeenCalledTimes(2);
    expect(onConverting).toHaveBeenCalledOnce();
  });

  it("resolves false when the server cannot serve the format", async () => {
    probeFormatDownload.mockResolvedValueOnce({
      status: 406,
      retryAfterSeconds: null,
    });
    const onConverting = vi.fn();

    await expect(waitForFormatDownload(HREF, { onConverting })).resolves.toBe(
      false,
    );
    expect(onConverting).not.toHaveBeenCalled();
  });

  it("stops probing and resolves false once aborted during the wait", async () => {
    probeFormatDownload.mockResolvedValue({
      status: 202,
      retryAfterSeconds: 5,
    });
    const controller = new AbortController();

    const result = waitForFormatDownload(HREF, { signal: controller.signal });
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    await vi.advanceTimersByTimeAsync(60_000);

    await expect(result).resolves.toBe(false);
    expect(probeFormatDownload).toHaveBeenCalledOnce();
  });
});
