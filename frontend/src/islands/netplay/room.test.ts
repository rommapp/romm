import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
  type Mock,
} from "vitest";
import type { RoomPlayers } from "./contract";
import { RoomClient, type NetplaySocket, type RoomEvents } from "./room";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Handler = (...args: any[]) => void;
type Answer = (refusal?: string | null, players?: RoomPlayers) => void;

class FakeSocket implements NetplaySocket {
  id = "sid-a";
  connected = false;
  readonly sent: [string, ...unknown[]][] = [];
  /** What the server answers to each request, in turn. */
  answers: [string | null, RoomPlayers?][] = [];
  private readonly handlers = new Map<string, Handler>();

  connect() {
    this.connected = true;
    this.fire("connect");
  }
  disconnect() {
    this.connected = false;
  }
  drop(reason = "transport close") {
    this.connected = false;
    this.fire("disconnect", reason);
  }
  on(event: string, handler: Handler) {
    this.handlers.set(event, handler);
  }
  off(event: string) {
    this.handlers.delete(event);
  }
  emit(event: string, ...args: unknown[]) {
    this.sent.push([event, ...args]);
    const answer = args.at(-1);
    if (typeof answer === "function") {
      const next = this.answers.shift();
      if (next) (answer as Answer)(...next);
    }
  }
  fire(event: string, ...args: unknown[]) {
    this.handlers.get(event)?.(...args);
  }
  names() {
    return this.sent.map(([event]) => event);
  }
}

const TICKET = { gameId: 7, core: "fceumm", build: "b1", playerName: "Ana" };
const PLAYERS: RoomPlayers = {
  a: {
    socketId: "sid-a",
    player_name: "Ana",
    slot: 0,
    game_id: "7",
    connected: true,
  },
  b: {
    socketId: "sid-b",
    player_name: "Bo",
    slot: 1,
    game_id: "7",
    connected: true,
  },
};

let socket: FakeSocket;
let events: { [Name in keyof RoomEvents]: Mock<RoomEvents[Name]> };
let room: RoomClient;

beforeEach(() => {
  vi.useFakeTimers();
  socket = new FakeSocket();
  events = {
    onPlayers: vi.fn(),
    onSignal: vi.fn(),
    onDatagram: vi.fn(),
    onStream: vi.fn(),
    onReturn: vi.fn(),
    onReplaced: vi.fn(),
  };
  room = new RoomClient(socket, "a", events);
});
afterEach(() => vi.useRealTimers());

describe("RoomClient", () => {
  it("opens a room with what the server checks", async () => {
    socket.answers = [[null]];
    await room.open("r1", TICKET, {
      roomName: "Ana's room",
      maxPlayers: 2,
      password: "hush",
    });
    expect(socket.sent[0]![0]).toBe("open-room");
    expect(socket.sent[0]![1]).toEqual({
      maxPlayers: 2,
      password: "hush",
      extra: {
        sessionid: "r1",
        playerId: "a",
        player_name: "Ana",
        game_id: "7",
        core: "fceumm",
        build: "b1",
        room_name: "Ana's room",
      },
    });
    expect(room.ready).toBe(true);
  });

  it.each([
    ["Different emulator build", "build"],
    ["Room not found", "missing"],
    ["Room is full", "full"],
    ["Incorrect password", "password"],
    ["Not authorized to join this room", "forbidden"],
    ["This game cannot use a link cable", "noLink"],
    ["Room is busy, try again", "busy"],
    ["Something new", "unknown"],
  ])("names the refusal %s", async (answer, reason) => {
    socket.answers = [[answer]];
    await expect(room.join("r1", TICKET)).rejects.toMatchObject({ reason });
    expect(room.ready).toBe(false);
  });

  it("gives up on a server that never answers", async () => {
    const refused = expect(room.join("r1", TICKET)).rejects.toMatchObject({
      message: "offline",
    });
    await vi.advanceTimersByTimeAsync(10_000);
    await refused;
  });

  it("takes only bytes meant for this player, from players in the room", async () => {
    socket.answers = [[null, PLAYERS]];
    await room.join("r1", TICKET);
    const bytes = Uint8Array.of(1).buffer;
    socket.fire("input", { from: "b", to: null, bytes });
    socket.fire("input", { from: "b", to: "c", bytes });
    socket.fire("input", { from: "x", to: null, bytes });
    socket.fire("input", { from: "b", to: null, bytes: 4_000_000_000 });
    socket.fire("data-message", { from: "b", to: "a", bytes });
    socket.fire("webrtc-signal", { sender: "sid-b", offer: { sdp: "s" } });
    expect(events.onDatagram).toHaveBeenCalledExactlyOnceWith(
      "b",
      Uint8Array.of(1),
    );
    expect(events.onStream).toHaveBeenCalledOnce();
    expect(events.onSignal).toHaveBeenCalledWith("b", { offer: { sdp: "s" } });
  });

  it("comes back to its room after a drop, once the server lets go of the old socket", async () => {
    socket.answers = [
      [null, PLAYERS],
      ["Player already in room"],
      [null, PLAYERS],
    ];
    await room.join("r1", TICKET, "hush");
    socket.drop();
    expect(room.ready).toBe(false);
    socket.connect();
    await vi.advanceTimersByTimeAsync(0);
    expect(events.onReturn).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(2000);
    expect(events.onReturn).toHaveBeenCalledOnce();
    expect(room.ready).toBe(true);
    expect(socket.sent.at(-1)![1]).toMatchObject({ password: "hush" });
  });

  it("does not join twice when a drop swallowed the first answer", async () => {
    socket.answers = [[null, PLAYERS]];
    await room.join("r1", TICKET);
    socket.drop();
    socket.connect();
    socket.drop();
    socket.answers = [[null, PLAYERS]];
    socket.connect();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(events.onReturn).toHaveBeenCalledOnce();
    expect(socket.names()).toEqual(["join-room", "join-room", "join-room"]);
  });

  it("opens its room again when the server forgot it", async () => {
    socket.answers = [[null], ["Room not found"], [null]];
    await room.open("r1", TICKET, { roomName: "x", maxPlayers: 2 });
    socket.drop();
    socket.connect();
    await vi.advanceTimersByTimeAsync(0);
    expect(socket.names()).toEqual(["open-room", "join-room", "open-room"]);
    expect(events.onReturn).toHaveBeenCalledOnce();
  });

  it("gives its seat up to another tab instead of taking it back", async () => {
    socket.answers = [[null, PLAYERS]];
    await room.join("r1", TICKET);
    socket.drop("io server disconnect");
    socket.connect();
    await vi.advanceTimersByTimeAsync(5000);
    expect(events.onReplaced).toHaveBeenCalledOnce();
    expect(socket.names()).toEqual(["join-room"]);
  });

  it("does not come back to a room it left", async () => {
    socket.answers = [[null, PLAYERS]];
    await room.join("r1", TICKET);
    room.leave();
    socket.connect();
    await vi.advanceTimersByTimeAsync(5000);
    expect(socket.names()).toEqual(["join-room", "leave-room"]);
  });
});
