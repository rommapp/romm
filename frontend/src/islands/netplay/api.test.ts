import { describe, expect, it, vi } from "vitest";
import { fetchRooms } from "./api";

describe("fetchRooms", () => {
  it("lists the rooms for the game", async () => {
    const rooms = { s1: { room_name: "Room", core: "fceumm", link: false } };
    const fetchMock = vi
      .fn()
      .mockResolvedValue({ ok: true, json: () => Promise.resolve(rooms) });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchRooms(7)).resolves.toEqual(rooms);
    expect(fetchMock).toHaveBeenCalledWith("/api/netplay/list?game_id=7");
  });

  it("returns no rooms when the listing fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false }));
    await expect(fetchRooms(7)).resolves.toEqual({});

    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    await expect(fetchRooms(7)).resolves.toEqual({});
  });
});
