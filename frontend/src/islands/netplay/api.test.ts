import { describe, expect, it, vi } from "vitest";
import { fetchOpenRooms, fetchRollbackRooms } from "./api";

describe("fetchOpenRooms", () => {
  it("lists only the streamed rooms for the game", async () => {
    const rooms = {
      s1: {
        room_name: "Room",
        current: 1,
        max: 4,
        player_name: "p",
        hasPassword: false,
        mode: "stream",
        core: null,
        link: false,
      },
    };
    const rollback = { ...rooms.s1, mode: "rollback", core: "fceumm" };
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ ...rooms, s2: rollback }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchOpenRooms(7)).resolves.toEqual(rooms);
    expect(fetchMock).toHaveBeenCalledWith("/api/netplay/list?game_id=7");
    await expect(fetchRollbackRooms(7)).resolves.toEqual({ s2: rollback });
  });

  it("returns no rooms when the listing fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false }));
    await expect(fetchOpenRooms(7)).resolves.toEqual({});

    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    await expect(fetchOpenRooms(7)).resolves.toEqual({});
  });
});
