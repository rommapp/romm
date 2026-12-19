import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "@/services/api";
import { fetchSocketAuth, socketAuth } from "@/services/socket-auth";

vi.mock("@/services/api", () => ({ default: { post: vi.fn() } }));

const post = vi.mocked(api.post);

describe("fetchSocketAuth", () => {
  beforeEach(() => {
    post.mockReset();
  });

  it("sends the session's ticket", async () => {
    post.mockResolvedValue({ data: { ticket: "t1" } });

    await expect(fetchSocketAuth()).resolves.toEqual({ ticket: "t1" });
    expect(post).toHaveBeenCalledWith("/auth/socket-ticket");
  });

  it("connects anonymously without a session", async () => {
    post.mockResolvedValue({ data: { ticket: null } });

    await expect(fetchSocketAuth()).resolves.toEqual({});
  });

  it("connects anonymously when the ticket request fails", async () => {
    post.mockRejectedValue(new Error("offline"));

    await expect(fetchSocketAuth()).resolves.toEqual({});
  });

  it("hands the payload to Socket.IO's callback", async () => {
    post.mockResolvedValue({ data: { ticket: "t2" } });
    const cb = vi.fn();

    socketAuth(cb);

    await vi.waitFor(() => expect(cb).toHaveBeenCalledWith({ ticket: "t2" }));
  });
});
