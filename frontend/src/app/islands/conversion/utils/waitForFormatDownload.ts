import romApi from "@/app/services/api/rom";

// A conversion can take a while on large discs; stop polling after about an hour.
const FORMAT_POLL_SECONDS = 30;
const FORMAT_POLL_LIMIT = 120;

/** Probes a format download until it is ready, resolving false if it can't be served or `signal` aborts. */
export async function waitForFormatDownload(
  href: string,
  {
    onConverting,
    signal,
  }: { onConverting?: () => void; signal?: AbortSignal } = {},
): Promise<boolean> {
  let probe = await romApi.probeFormatDownload(href);
  if (probe.status === 202) onConverting?.();
  let polls = 0;
  while (probe.status === 202 && polls++ < FORMAT_POLL_LIMIT) {
    const seconds = probe.retryAfterSeconds ?? FORMAT_POLL_SECONDS;
    await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
    if (signal?.aborted) return false;
    probe = await romApi.probeFormatDownload(href);
  }
  return !signal?.aborted && (probe.status === 200 || probe.status === 206);
}
