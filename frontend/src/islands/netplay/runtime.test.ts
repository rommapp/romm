import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { socketAuth } from "@/services/socket-auth";
import { installNetplayHostAudioTap, patchNetplaySocketIo } from "./runtime";

describe("patchNetplaySocketIo", () => {
  afterEach(() => {
    delete window.io;
  });

  it("connects netplay over websocket on the mounted path", () => {
    const io = vi.fn();
    window.io = io;
    patchNetplaySocketIo();

    window.io("https://romm.example", { transports: ["polling", "websocket"] });

    expect(io).toHaveBeenCalledWith("https://romm.example", {
      path: "/netplay/socket.io",
      transports: ["websocket"],
      auth: socketAuth,
    });
  });

  it("wraps the global only once", () => {
    const io = vi.fn();
    window.io = io;
    patchNetplaySocketIo();
    patchNetplaySocketIo();

    window.io("https://romm.example");

    expect(io).toHaveBeenCalledTimes(1);
  });
});

describe("installNetplayHostAudioTap", () => {
  class FakeAudioNode {
    targets: unknown[] = [];
    gain = { value: 1 };
    stream = { id: "capture" };
    context: FakeAudioContext;
    constructor(context: FakeAudioContext) {
      this.context = context;
    }
    connect(target: unknown) {
      this.targets.push(target);
      return target;
    }
  }
  class FakeAudioContext {
    destination = new FakeAudioNode(this);
    createGain() {
      return new FakeAudioNode(this);
    }
    createMediaStreamDestination() {
      return new FakeAudioNode(this);
    }
  }

  const nativeConnect = FakeAudioNode.prototype.connect;
  const fallbackStream = { id: "fallback" } as unknown as MediaStream;
  function createNetplay() {
    return {
      _captureHostAudio: vi.fn((): MediaStream | null => fallbackStream),
      _hostAudioDest: null as MediaStreamAudioDestinationNode | null,
      _audioBoostFactor: 1.5,
    };
  }

  beforeEach(() => {
    vi.stubGlobal("AudioNode", FakeAudioNode);
  });

  afterEach(() => {
    FakeAudioNode.prototype.connect = nativeConnect;
  });

  it("streams what the core plays to the destination", () => {
    const patch = installNetplayHostAudioTap();
    const context = new FakeAudioContext();
    const source = new FakeAudioNode(context);
    source.connect(context.destination);
    const netplay = createNetplay();
    patch(netplay);

    const stream = netplay._captureHostAudio();

    const output = netplay._hostAudioDest as unknown as FakeAudioNode;
    expect(stream).toBe(output.stream);
    const [played, boost] = source.targets as FakeAudioNode[];
    expect(played).toBe(context.destination);
    expect(boost?.targets).toEqual([output]);
    expect(boost?.gain.value).toBe(1.5);
  });

  it("leaves other connections alone", () => {
    installNetplayHostAudioTap();
    const context = new FakeAudioContext();
    const source = new FakeAudioNode(context);
    const gain = context.createGain();

    source.connect(gain);

    expect(source.targets).toEqual([gain]);
  });

  it("falls back to EmulatorJS capture before anything plays", () => {
    const patch = installNetplayHostAudioTap();
    const netplay = createNetplay();
    patch(netplay);

    expect(netplay._captureHostAudio()).toBe(fallbackStream);
  });

  it("tees each connection once when installed twice", () => {
    installNetplayHostAudioTap();
    installNetplayHostAudioTap();
    const context = new FakeAudioContext();
    const source = new FakeAudioNode(context);

    source.connect(context.destination);

    expect(source.targets).toHaveLength(2);
  });
});
