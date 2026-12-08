// A paused clip keeps its request open too, so only the clip played last may
// hold one. Hover previews have a slot of their own and never stop a clip.
type Holder = {
  owner: object;
  release: () => void;
  onRelease: () => void;
};
const holders: { clip: Holder | null; preview: Holder | null } = {
  clip: null,
  preview: null,
};

function forget(owner: object) {
  if (holders.clip?.owner === owner) holders.clip = null;
  if (holders.preview?.owner === owner) holders.preview = null;
}

// Dropping the src aborts the in-flight request; pause() alone keeps it open
// and ties up a browser connection.
export function releaseMedia(el: HTMLMediaElement) {
  forget(el);
  el.pause();
  el.removeAttribute("src");
  el.load();
}

function displace(holder: Holder | null, owner: object) {
  if (!holder || holder.owner === owner) return;
  holder.release();
  holder.onRelease();
}

function claim(holder: Holder) {
  const { clip, preview } = holders;
  holders.clip = holder;
  displace(clip, holder.owner);
  displace(preview, holder.owner);
}

// Call when a clip starts playing. The clip and preview played before it are
// released, and their owners make them playable again (onRelease).
export function claimMedia(el: HTMLMediaElement, onRelease: () => void) {
  claim({ owner: el, release: () => releaseMedia(el), onRelease });
}

// claimMedia for a player this page can't release directly, such as an
// embedded iframe: `pause` stops it when another clip plays.
export function claimPlayer(owner: object, pause: () => void) {
  claim({ owner, release: pause, onRelease: () => undefined });
}

export function releasePlayer(owner: object) {
  forget(owner);
}

// claimMedia for a hover preview: it only displaces the preview before it.
export function claimPreview(el: HTMLMediaElement, onRelease: () => void) {
  const { preview } = holders;
  holders.preview = { owner: el, release: () => releaseMedia(el), onRelease };
  displace(preview, el);
}
