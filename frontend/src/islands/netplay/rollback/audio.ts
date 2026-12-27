/** How much sound is queued ahead, to cover for late frames. */
const LEAD_SECONDS = 0.05;
const MAX_QUEUED_SECONDS = 0.15;

/** Plays the sound of each shown frame right after the one before it. */
export class FrameAudio {
  private readonly context: AudioContext;
  private readonly sampleRate: number;
  private readonly output: GainNode;
  private next = 0;

  constructor(context: AudioContext, sampleRate: number) {
    this.context = context;
    this.sampleRate = sampleRate;
    this.output = context.createGain();
    this.output.connect(context.destination);
  }

  /** Sets the loudness, from 0 to 1. */
  setVolume(volume: number): void {
    this.output.gain.value = volume;
  }

  close(): void {
    this.output.disconnect();
  }

  push(samples: Int16Array): void {
    const length = samples.length / 2;
    const now = this.context.currentTime;
    if (!length || this.context.state !== "running") return;
    if (this.next < now) this.next = now + LEAD_SECONDS;
    // A side that runs fast to catch up drops sound rather than lagging behind it.
    if (this.next > now + MAX_QUEUED_SECONDS) return;
    const buffer = this.context.createBuffer(2, length, this.sampleRate);
    for (let channel = 0; channel < 2; channel++) {
      const out = buffer.getChannelData(channel);
      for (let i = 0; i < length; i++) {
        out[i] = samples[i * 2 + channel]! / 32768;
      }
    }
    const source = this.context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.output);
    source.start(this.next);
    this.next += buffer.duration;
  }
}
