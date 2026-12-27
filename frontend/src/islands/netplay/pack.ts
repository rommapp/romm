// deflate-raw leaves out a checksum, since the machine's hash checks the result.
const FORMAT = "deflate-raw";

async function* through(
  bytes: Uint8Array<ArrayBuffer>,
  stream: CompressionStream | DecompressionStream,
): AsyncGenerator<Uint8Array> {
  const writer = stream.writable.getWriter();
  // A failure reaches the reader below as well, which reports it.
  writer.write(bytes).catch(() => undefined);
  writer.close().catch(() => undefined);
  const reader = stream.readable.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    yield value;
  }
}

/** The parts as one run of bytes. */
export function joined(parts: readonly Uint8Array[]): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(parts.reduce((sum, p) => sum + p.length, 0));
  let at = 0;
  for (const part of parts) {
    bytes.set(part, at);
    at += part.length;
  }
  return bytes;
}

/** Compresses off the main thread. */
export async function pack(
  bytes: Uint8Array<ArrayBuffer>,
): Promise<Uint8Array<ArrayBuffer>> {
  const parts: Uint8Array[] = [];
  for await (const part of through(bytes, new CompressionStream(FORMAT))) {
    parts.push(part);
  }
  return joined(parts);
}

/**
 * Restores what `pack` made.
 *
 * Args:
 *   size: the size it must unpack to, so a peer cannot fill this side's memory.
 */
export async function unpack(
  bytes: Uint8Array<ArrayBuffer>,
  size: number,
): Promise<Uint8Array<ArrayBuffer>> {
  const parts: Uint8Array[] = [];
  let length = 0;
  for await (const part of through(bytes, new DecompressionStream(FORMAT))) {
    length += part.length;
    if (length > size) break;
    parts.push(part);
  }
  if (length !== size) throw new Error("The unpacked state has the wrong size");
  return joined(parts);
}
