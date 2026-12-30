import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import streamingApi from "@/app/islands/streaming/api";

const post = vi.hoisted(() => vi.fn());

vi.mock("@/app/services/api", () => ({
  default: { post },
  keepaliveHeaders: () => ({}),
}));

describe("releaseSessionKeepalive", () => {
  const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response());

  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
  });

  it("names the container and the claim where URLSearchParams has no size", async () => {
    // Chrome 111-112 and Safari 16.4 are in .browserslistrc and predate it.
    const { prototype } = URLSearchParams;
    const size = Object.getOwnPropertyDescriptor(prototype, "size")!;
    Reflect.deleteProperty(prototype, "size");
    onTestFinished(() => {
      Object.defineProperty(prototype, "size", size);
    });

    await streamingApi.releaseSessionKeepalive(
      "ps2",
      "WEBSTATION-DEV",
      "2026-09-17T12:00:00+00:00",
    );

    expect(fetchMock.mock.calls[0]![0]).toBe(
      "/api/streaming/sessions/ps2?container=WEBSTATION-DEV&claimed_at=2026-09-17T12%3A00%3A00%2B00%3A00",
    );
  });

  it("sends no query when there is nothing to name", async () => {
    await streamingApi.releaseSessionKeepalive("ps2");

    expect(fetchMock.mock.calls[0]![0]).toBe("/api/streaming/sessions/ps2");
  });
});

describe("saveAndExitKeepalive", () => {
  const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response());

  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
  });

  it("names the container and the claim it saves", async () => {
    await streamingApi.saveAndExitKeepalive(
      "ps2",
      0,
      "WEBSTATION-DEV",
      "2026-09-17T12:00:00+00:00",
    );

    expect(fetchMock.mock.calls[0]![0]).toBe(
      "/api/streaming/sessions/ps2/save-and-exit?container=WEBSTATION-DEV&claimed_at=2026-09-17T12%3A00%3A00%2B00%3A00",
    );
  });
});

describe("saveAndExit", () => {
  beforeEach(() => {
    post.mockReset();
  });

  it("names the container and the claim it saves", async () => {
    await streamingApi.saveAndExit(
      "ps2",
      0,
      true,
      "WEBSTATION-DEV",
      "2026-09-17T12:00:00+00:00",
    );

    expect(post).toHaveBeenCalledWith(
      "/streaming/sessions/ps2/save-and-exit",
      { slot: 0, wait: true },
      {
        params: {
          container: "WEBSTATION-DEV",
          claimed_at: "2026-09-17T12:00:00+00:00",
        },
      },
    );
  });
});

describe("claimSession", () => {
  beforeEach(() => {
    post.mockReset();
  });

  it("sends channel_id and snapshot_id for a lane pick and omits save_id", async () => {
    const channelId = "0192f1c4-0000-7000-8000-000000000001";
    await streamingApi.claimSession(
      42,
      undefined,
      9,
      undefined,
      undefined,
      false,
      undefined,
      channelId,
      15,
    );

    expect(post).toHaveBeenCalledWith("/streaming/sessions", {
      rom_id: 42,
      channel_id: channelId,
      snapshot_id: 15,
      multiplayer: false,
    });
  });

  it("sends only channel_id when booting a lane's current snapshot", async () => {
    const channelId = "0192f1c4-0000-7000-8000-000000000001";
    await streamingApi.claimSession(
      42,
      undefined,
      undefined,
      undefined,
      undefined,
      undefined,
      undefined,
      channelId,
    );

    expect(post).toHaveBeenCalledWith("/streaming/sessions", {
      rom_id: 42,
      channel_id: channelId,
    });
  });

  it("sends save_id and ignores snapshot_id when no lane is picked", async () => {
    await streamingApi.claimSession(
      42,
      undefined,
      9,
      undefined,
      undefined,
      undefined,
      undefined,
      undefined,
      15,
    );

    expect(post).toHaveBeenCalledWith("/streaming/sessions", {
      rom_id: 42,
      save_id: 9,
    });
  });
});
