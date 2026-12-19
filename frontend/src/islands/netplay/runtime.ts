import { socketAuth } from "@/services/socket-auth";

/** Points EmulatorJS netplay at RomM's mounted Socket.IO server. */
export function patchNetplaySocketIo() {
  if (!window.io || window.io.__rommNetplayPatched) return;
  const originalIo = window.io;
  const patchedIo = ((url: string, opts?: Record<string, unknown>) =>
    originalIo(url, {
      ...opts,
      path: "/netplay/socket.io",
      // Gunicorn runs several workers without sticky sessions, so a polling
      // request can land on a worker that never saw the handshake.
      transports: ["websocket"],
      auth: socketAuth,
    })) as NonNullable<Window["io"]>;
  patchedIo.__rommNetplayPatched = true;
  window.io = patchedIo;
}

interface NetplayHostAudio {
  _captureHostAudio: () => MediaStream | null;
  _hostAudioDest: MediaStreamAudioDestinationNode | null;
  _audioBoostFactor?: number;
}

interface AudioCapture {
  boost: GainNode;
  output: MediaStreamAudioDestinationNode;
}

type PatchNetplayHostAudio = (netplay: NetplayHostAudio) => void;

let hostAudioTap: {
  connect: AudioNode["connect"];
  patch: PatchNetplayHostAudio;
} | null = null;

// Netplay only captures OpenAL nodes, but nightly cores' rwebaudio driver
// connects each buffer straight to `destination`. Install before the core boots.
/** Tees audio bound for any destination into a stream netplay sends guests. */
export function installNetplayHostAudioTap(): PatchNetplayHostAudio {
  // A second tee would double the captured volume.
  if (hostAudioTap?.connect === AudioNode.prototype.connect) {
    return hostAudioTap.patch;
  }
  const captures = new WeakMap<AudioContext, AudioCapture>();
  let lastContext: AudioContext | null = null;
  // eslint-disable-next-line @typescript-eslint/unbound-method -- called through Reflect.apply
  const nativeConnect = AudioNode.prototype.connect;
  const nativeConnectNode = (node: AudioNode, target: AudioNode) =>
    Reflect.apply(nativeConnect, node, [target]);

  const captureFor = (context: AudioContext) => {
    let capture = captures.get(context);
    if (!capture) {
      capture = {
        boost: context.createGain(),
        output: context.createMediaStreamDestination(),
      };
      nativeConnectNode(capture.boost, capture.output);
      captures.set(context, capture);
    }
    return capture;
  };

  const connect = function (this: AudioNode, ...args: unknown[]) {
    const result = Reflect.apply(nativeConnect, this, args);
    const context = this.context as AudioContext;
    if (args[0] === context.destination) {
      nativeConnectNode(this, captureFor(context).boost);
      lastContext = context;
    }
    return result;
  } as AudioNode["connect"];
  AudioNode.prototype.connect = connect;

  const patch: PatchNetplayHostAudio = (netplay) => {
    const captureHostAudio = netplay._captureHostAudio.bind(netplay);
    netplay._captureHostAudio = () => {
      if (!lastContext) return captureHostAudio();
      const capture = captureFor(lastContext);
      capture.boost.gain.value = netplay._audioBoostFactor ?? 1;
      netplay._hostAudioDest = capture.output;
      return capture.output.stream;
    };
  };
  hostAudioTap = { connect, patch };
  return patch;
}
