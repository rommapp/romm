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

  it("retries once, so a refreshed CSRF token gets the ticket", async () => {
    post
      .mockRejectedValueOnce(new Error("CSRF token verification failed"))
      .mockResolvedValueOnce({ data: { ticket: "t3" } });

    await expect(fetchSocketAuth()).resolves.toEqual({ ticket: "t3" });
    expect(post).toHaveBeenCalledTimes(2);
  });

  it("connects anonymously when every ticket request fails", async () => {
    post.mockRejectedValue(new Error("offline"));

    await expect(fetchSocketAuth()).resolves.toEqual({});
    expect(post).toHaveBeenCalledTimes(2);
  });

  it("hands the payload to Socket.IO's callback", async () => {
    post.mockResolvedValue({ data: { ticket: "t2" } });
    const cb = vi.fn();

    socketAuth(cb);

    await vi.waitFor(() => expect(cb).toHaveBeenCalledWith({ ticket: "t2" }));
  });
});
