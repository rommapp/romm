// rommking: a state saved into a named slot carries ".slotN." or ".autosave."
// in its file name (the backend puts it where a capture stamp would go).
const SLOT_RE = /\.(slot([1-9])|autosave)\./;

/** "Slot 3" / "Autosave" for a slot state, or null for any other file. */
export function stateSlotLabel(fileName: string | null | undefined): string | null {
  if (!fileName) return null;
  const m = SLOT_RE.exec(fileName);
  if (!m) return null;
  return m[1] === "autosave" ? "Autosave" : `Slot ${m[2]}`;
}

/** The name to show for an asset: its slot label when it has one. */
export function assetDisplayName(fileName: string): string {
  return stateSlotLabel(fileName) ?? fileName;
}

/** The slot number (1-9) a state was saved into, or null. */
export function stateSlotNumber(fileName: string | null | undefined): number | null {
  if (!fileName) return null;
  const m = SLOT_RE.exec(fileName);
  return m && m[2] ? Number(m[2]) : null;
}
