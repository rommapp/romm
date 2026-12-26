import { describe, expect, it, vi } from "vitest";
import { useJoinStreamConfirm } from "./useJoinStreamConfirm";

const push = vi.fn();
const confirmFn = vi.fn();

vi.mock("vue-i18n");
vi.mock("vue-router", () => ({
  useRouter: () => ({ push }),
}));
vi.mock("@/app/composables/useConfirm", () => ({
  useConfirm: () => confirmFn,
}));

const target = {
  romId: 1,
  romName: "Chrono Trigger",
  hostUsername: "ada",
  container: null,
};

describe("useJoinStreamConfirm", () => {
  it("does not navigate until the user confirms", async () => {
    confirmFn.mockResolvedValue(false);
    const { joinStream } = useJoinStreamConfirm();

    await joinStream(target);

    expect(push).not.toHaveBeenCalled();
  });

  it("navigates with the join intent once confirmed", async () => {
    confirmFn.mockResolvedValue(true);
    const { joinStream } = useJoinStreamConfirm();

    await joinStream(target);

    expect(push).toHaveBeenCalledWith("/rom/1/stream?join=1");
  });

  it("carries the container into the join URL", async () => {
    confirmFn.mockResolvedValue(true);
    const { joinStream } = useJoinStreamConfirm();

    await joinStream({ ...target, container: "http://box:8000" });

    expect(push).toHaveBeenCalledWith(
      "/rom/1/stream?join=1&container=http%3A%2F%2Fbox%3A8000",
    );
  });

  it("names the host in the confirmation", async () => {
    confirmFn.mockResolvedValue(false);
    const { joinStream } = useJoinStreamConfirm();

    await joinStream(target);

    expect(confirmFn.mock.calls[0]![0].title).toBe(
      'rom.confirm-join-title-of:{"user":"ada"}',
    );
  });

  it("falls back to an unnamed prompt when the host is unknown", async () => {
    confirmFn.mockResolvedValue(false);
    const { joinStream } = useJoinStreamConfirm();

    await joinStream({ ...target, hostUsername: null });

    expect(confirmFn.mock.calls[0]![0].title).toBe("rom.confirm-join-title");
  });
});
