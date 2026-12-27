import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Mesh, type Path, type Relay, type Signal } from "./transport";

/** A data channel whose far end is another in the same process. */
class FakeChannel {
  readyState = "connecting";
  binaryType = "";
  onmessage: ((event: { data: ArrayBuffer }) => void) | null = null;
  onclose: (() => void) | null = null;
  far: FakeChannel | null = null;
  muted = false;

  send(bytes: Uint8Array<ArrayBuffer>) {
    const { far } = this;
    if (!far || this.muted) return;
    const data = bytes.slice().buffer;
    setTimeout(() => far.onmessage?.({ data }), 5);
  }
}

const connections: FakeConnection[] = [];

/** Connects to the offer that names it, unless `blocked`. */
class FakeConnection {
  static blocked = false;
  connectionState = "new";
  onicecandidate: ((event: { candidate: null }) => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  remoteDescription: { sdp: string } | null = null;
  readonly channels: FakeChannel[] = [];
  private readonly name = `sdp-${connections.push(this) - 1}`;

  createDataChannel() {
    const channel = new FakeChannel();
    this.channels.push(channel);
    return channel;
  }
  createOffer() {
    return Promise.resolve({ sdp: this.name });
  }
  createAnswer() {
    return Promise.resolve({ sdp: this.name });
  }
  setLocalDescription() {
    return Promise.resolve();
  }
  setRemoteDescription(description: { type: string; sdp: string }) {
    this.remoteDescription = description;
    if (description.type === "answer" && !FakeConnection.blocked) {
      const far = connections[Number(description.sdp.slice(4))]!;
      this.channels.forEach((channel, i) => {
        channel.far = far.channels[i]!;
        channel.far.far = channel;
        channel.readyState = channel.far.readyState = "open";
      });
    }
    return Promise.resolve();
  }
  addIceCandidate() {
    return Promise.resolve();
  }
  close() {
    for (const channel of this.channels) {
      channel.readyState = "closed";
      const { far } = channel;
      channel.far = null;
      if (far) {
        far.readyState = "closed";
        far.far = null;
        setTimeout(() => far.onclose?.(), 5);
      }
    }
  }
}

function room(ids: string[]) {
  const meshes = new Map<string, Mesh>();
  const online = new Set(ids);
  const relayed = { datagrams: 0, streams: 0 };
  const paths = new Map<string, Path[]>();
  const inputs = new Map<string, string[]>(ids.map((id) => [id, []]));
  const messages = new Map<string, Uint8Array[]>(ids.map((id) => [id, []]));
  const reach = (from: string, to: string | undefined) =>
    ids.filter((id) => id !== from && online.has(id) && (!to || id === to));
  for (const self of ids) {
    const relay: Relay = {
      get ready() {
        return online.has(self);
      },
      signal: (peer, signal: Signal) => {
        if (!online.has(self)) return;
        for (const id of reach(self, peer)) {
          setTimeout(
            () => void meshes.get(id)!.links.get(self)!.receiveSignal(signal),
            10,
          );
        }
      },
      datagram: (bytes, peer) => {
        relayed.datagrams++;
        for (const id of reach(self, peer)) {
          setTimeout(
            () => meshes.get(id)!.links.get(self)!.receiveDatagram(bytes),
            20,
          );
        }
      },
      stream: (peer, bytes) => {
        relayed.streams++;
        for (const id of reach(self, peer)) {
          setTimeout(
            () => meshes.get(id)!.links.get(self)!.receiveStream(bytes),
            20,
          );
        }
      },
    };
    meshes.set(
      self,
      new Mesh({
        self,
        relay,
        createConnection: () =>
          new FakeConnection() as unknown as RTCPeerConnection,
        onInput: (peer, bytes) =>
          inputs.get(self)!.push(`${peer}:${bytes.join()}`),
        onMessage: (_peer, bytes) => messages.get(self)!.push(bytes),
        onPath: (peer, path) =>
          paths.set(`${self}>${peer}`, [
            ...(paths.get(`${self}>${peer}`) ?? []),
            path,
          ]),
        now: () => Date.now(),
      }),
    );
  }
  for (const self of ids) {
    for (const peer of ids) if (peer !== self) meshes.get(self)!.add(peer);
  }
  return { meshes, online, relayed, paths, inputs, messages };
}

const pathOf = (mesh: Mesh, peer: string) => mesh.links.get(peer)!.path;

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(1_000_000);
  connections.length = 0;
  FakeConnection.blocked = false;
});
afterEach(() => vi.useRealTimers());

describe("Mesh", () => {
  it("talks through the relay at once and moves to a direct line", async () => {
    const { meshes, paths, relayed, inputs } = room(["a", "b"]);
    await vi.advanceTimersByTimeAsync(2000);
    expect(paths.get("a>b")).toEqual(["relay", "direct"]);
    expect(paths.get("b>a")).toEqual(["relay", "direct"]);
    const before = relayed.datagrams;
    meshes.get("a")!.sendInput(Uint8Array.of(9));
    await vi.advanceTimersByTimeAsync(50);
    expect(inputs.get("b")).toEqual(["a:9"]);
    expect(relayed.datagrams).toBe(before);
    expect(meshes.get("a")!.links.get("b")!.rtt).toBeGreaterThan(0);
  });

  it("stays on the relay when no direct line forms, and measures it", async () => {
    FakeConnection.blocked = true;
    const { meshes, inputs, messages } = room(["a", "b"]);
    await vi.advanceTimersByTimeAsync(5000);
    const a = meshes.get("a")!;
    expect(pathOf(a, "b")).toBe("relay");
    a.sendInput(Uint8Array.of(1));
    a.post("b", Uint8Array.of(2, 3));
    await vi.advanceTimersByTimeAsync(50);
    expect(inputs.get("b")).toEqual(["a:1"]);
    expect(messages.get("b")).toEqual([Uint8Array.of(2, 3)]);
    expect(Math.round(a.links.get("b")!.rtt!)).toBe(40);
    FakeConnection.blocked = false;
    await vi.advanceTimersByTimeAsync(60_000);
    expect(pathOf(a, "b")).toBe("direct");
  });

  it("falls back to the relay when the direct line drops, then finds another", async () => {
    const { meshes, inputs, messages } = room(["a", "b"]);
    await vi.advanceTimersByTimeAsync(2000);
    connections.at(-1)!.channels.forEach((channel) => {
      channel.muted = channel.far!.muted = true;
    });
    const a = meshes.get("a")!;
    a.post("b", Uint8Array.of(5));
    for (let i = 0; i < 60; i++) {
      a.sendInput(Uint8Array.of(i));
      await vi.advanceTimersByTimeAsync(16);
    }
    expect(pathOf(a, "b")).toBe("relay");
    await vi.advanceTimersByTimeAsync(2000);
    expect(inputs.get("b")).toContain("a:59");
    expect(messages.get("b")).toEqual([Uint8Array.of(5)]);
    await vi.advanceTimersByTimeAsync(5000);
    expect(pathOf(a, "b")).toBe("direct");
  });

  it("keeps a direct line while the server is gone", async () => {
    const { meshes, online, inputs } = room(["a", "b"]);
    await vi.advanceTimersByTimeAsync(2000);
    online.clear();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(pathOf(meshes.get("a")!, "b")).toBe("direct");
    meshes.get("b")!.sendInput(Uint8Array.of(4));
    await vi.advanceTimersByTimeAsync(50);
    expect(inputs.get("a")).toEqual(["b:4"]);
  });

  it("calls a peer silent once neither way answers", async () => {
    FakeConnection.blocked = true;
    const { meshes, online } = room(["a", "b"]);
    await vi.advanceTimersByTimeAsync(1000);
    online.delete("b");
    await vi.advanceTimersByTimeAsync(4000);
    expect(pathOf(meshes.get("a")!, "b")).toBe("silent");
    online.add("b");
    await vi.advanceTimersByTimeAsync(1000);
    expect(pathOf(meshes.get("a")!, "b")).toBe("relay");
  });

  it("links four players each to each, none passing on another's bytes", async () => {
    const ids = ["a", "b", "c", "d"];
    const { meshes, inputs, relayed } = room(ids);
    await vi.advanceTimersByTimeAsync(3000);
    for (const id of ids) {
      for (const peer of ids) {
        if (peer !== id) expect(pathOf(meshes.get(id)!, peer)).toBe("direct");
      }
    }
    const before = relayed.datagrams;
    meshes.get("c")!.sendInput(Uint8Array.of(8));
    await vi.advanceTimersByTimeAsync(50);
    for (const id of ["a", "b", "d"]) expect(inputs.get(id)).toEqual(["c:8"]);
    expect(relayed.datagrams).toBe(before);
  });
});
