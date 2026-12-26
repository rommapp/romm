// Saves and states the server has not taken yet, held in the browser with the
// frame captured when the game wrote them, until a later pass hands them over.
import axios from "axios";
import type { SaveSchema } from "@/__generated__";
import {
  heldPushSender,
  madeSnapshot,
  type HeldPush,
} from "@/app/islands/snapshots/session";
import { isCsrfFailure } from "@/app/services/api";
import saveApi from "@/app/services/api/save";
import { sessionStateName } from "@/app/services/api/state";
import storeAuth from "@/app/stores/auth";
import { errorMessage } from "@/app/utils/errorMessage";
import { openDb } from "@/lib/utils/idb";
import { uuidv7 } from "@/lib/utils/uuid";

const DB_NAME = "romm-player";
const DB_VERSION = 6;
const STORE_NAME = "pending-assets";
// Answers "what does this account still owe" from keys alone, and orders a
// game's captures oldest first, so the newest lands last and stays newest.
const OWNER_INDEX = "owner-kind-rom-captured";

export type PendingAssetKind = "save" | "state";

export interface PendingAsset {
  /** One row per capture, so two offline sessions cannot overwrite each other. */
  id: string;
  kind: PendingAssetKind;
  /** The account that captured it, stamped on write. */
  userId?: number | null;
  romId: number;
  /** Named at capture time, so a rom the server no longer has can still be announced. */
  romName: string;
  cover?: string | null;
  /** What the capture wrote, and the channel base it goes on. */
  held: HeldPush;
  capturedAt: number;
}

/** A row as the browser returns it; one from before channels holds no push. */
type StoredAsset = Omit<PendingAsset, "held"> & { held?: HeldPush };

interface HeldKey {
  id: string;
  kind: PendingAssetKind;
  romId: number;
  capturedAt: number;
}

/** A key of its own for one capture, so no other can write over it. */
export function pendingAssetId(romId: number): string {
  return `${romId}:${uuidv7()}`;
}

const CLAIM_LOCK_PREFIX = "romm-pending-asset:";

/**
 * Claims row `id` for a running session, so a pass in another tab leaves it to
 * that session. Web Locks only exists in a secure context; elsewhere this is a no-op.
 *
 * Returns:
 *   A function that releases the claim.
 */
export function claimPendingAsset(id: string): () => void {
  const locks = globalThis.navigator?.locks;
  if (!locks) return () => undefined;
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  locks.request(CLAIM_LOCK_PREFIX + id, () => held).catch(() => undefined);
  return release;
}

async function claimedIds(): Promise<Set<string>> {
  const locks = globalThis.navigator?.locks;
  if (!locks) return new Set();
  const { held = [] } = await locks.query();
  return new Set(
    held
      .map((lock) => lock.name ?? "")
      .filter((name) => name.startsWith(CLAIM_LOCK_PREFIX))
      .map((name) => name.slice(CLAIM_LOCK_PREFIX.length)),
  );
}

// The rows are the player's unsynced progress, so an upgrade keeps them: it
// only drops the stores this version has stopped using.
function upgradeDatabase(request: IDBOpenDBRequest) {
  const db = request.result;
  const names = Array.from(db.objectStoreNames);
  for (const name of names) {
    if (name !== STORE_NAME) db.deleteObjectStore(name);
  }
  const store = names.includes(STORE_NAME)
    ? request.transaction!.objectStore(STORE_NAME)
    : db.createObjectStore(STORE_NAME, { keyPath: "id" });
  for (const name of Array.from(store.indexNames)) {
    if (name !== OWNER_INDEX) store.deleteIndex(name);
  }
  if (!store.indexNames.contains(OWNER_INDEX)) {
    store.createIndex(OWNER_INDEX, ["userId", "kind", "romId", "capturedAt"]);
  }
}

function openDatabase(): Promise<IDBDatabase> {
  return openDb(DB_NAME, DB_VERSION, upgradeDatabase, "Pending asset storage");
}

// Storage is a best effort: a private window, a blocked origin or a failed
// upgrade must cost the player nothing, so every path resolves to null.
async function withStore<T>(
  mode: IDBTransactionMode,
  run: (store: IDBObjectStore) => IDBRequest,
): Promise<T | null> {
  if (typeof indexedDB === "undefined") return null;

  let db: IDBDatabase;
  try {
    db = await openDatabase();
  } catch (error) {
    console.error("Pending asset storage unavailable", error);
    return null;
  }

  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction(STORE_NAME, mode);
      const request = run(transaction.objectStore(STORE_NAME));
      // A delete that resolves on the request alone can still be rolled back,
      // which is how a row survives its own removal and syncs forever.
      transaction.oncomplete = () => resolve(request.result as T);
      transaction.onabort = () =>
        reject(transaction.error ?? new Error("Transaction aborted"));
      request.onerror = () =>
        reject(request.error ?? new Error("Request failed"));
    });
  } catch (error) {
    console.error("Pending asset storage failed", error);
    return null;
  } finally {
    // The connection closes once the transaction above commits.
    db.close();
  }
}

function currentUserId(): number | null {
  return storeAuth().user?.id ?? null;
}

// Rows the server has taken. A delete that does not stick would otherwise have
// this upload the same progress again on the next pass, and again after that.
const accepted = new Set<string>();

// A browser is shared: rows belong to the account that captured them, or one
// user's progress lands in the account of whoever signs in next.
async function heldKeys(
  kinds: readonly PendingAssetKind[],
): Promise<HeldKey[]> {
  const userId = currentUserId();
  const held: HeldKey[] = [];
  if (userId === null) return held;
  await withStore("readonly", (store) => {
    const request = store.index(OWNER_INDEX).openKeyCursor();
    request.onsuccess = () => {
      const cursor = request.result;
      if (!cursor) return;
      const [owner, kind, romId, capturedAt] = cursor.key as [
        number,
        PendingAssetKind,
        number,
        number,
      ];
      const id = cursor.primaryKey as string;
      if (owner === userId && kinds.includes(kind) && !accepted.has(id)) {
        held.push({ id, kind, romId, capturedAt });
      }
      cursor.continue();
    };
    return request;
  });
  return held.sort((a, b) => a.capturedAt - b.capturedAt);
}

const pendingAssetStore = {
  /**
   * Holds a capture for the account signed in.
   *
   * Returns:
   *   Whether the browser kept it, which a private window does not.
   */
  async write(entry: PendingAsset): Promise<boolean> {
    const key = await withStore<IDBValidKey>("readwrite", (store) =>
      store.put({ ...entry, userId: currentUserId() }),
    );
    return key !== null;
  },
  async clear(id: string) {
    await withStore("readwrite", (store) => store.delete(id));
  },
};

export default pendingAssetStore;

/** What the browser is still holding for a rom, save and state apart. */
export async function pendingAssetKinds(
  romId: number,
): Promise<Set<PendingAssetKind>> {
  const held = await heldKeys(["save", "state"]);
  return new Set(
    held.filter((row) => row.romId === romId).map((row) => row.kind),
  );
}

// A slot already holding newer progress from another device.
export function isSlotConflict(
  result?: PromiseSettledResult<unknown>,
): boolean {
  return (
    result?.status === "rejected" &&
    axios.isAxiosError(result.reason) &&
    result.reason.response?.status === 409
  );
}

// An archived save sits outside every slot, so it replaces nothing; it takes
// the stem a state does, the rom and the moment of the capture.
export async function uploadArchivedSave({
  rom,
  emulator,
  deviceId,
  capturedAt,
  bytes,
  extension = ".srm",
  screenshotBytes,
}: {
  rom: { id: number; fs_name_no_ext: string };
  emulator?: string | undefined;
  deviceId?: string | undefined;
  capturedAt: Date;
  bytes: ArrayBuffer | Uint8Array;
  extension?: string;
  screenshotBytes?: ArrayBuffer | undefined;
}): Promise<PromiseSettledResult<SaveSchema> | undefined> {
  const name = sessionStateName(rom, capturedAt);
  const type = "application/octet-stream";
  const [uploaded] = await saveApi.uploadSaves({
    rom,
    emulator,
    deviceId,
    savesToUpload: [
      {
        saveFile: new File([bytes as BlobPart], `${name}${extension}`, {
          type,
        }),
        screenshotFile: screenshotBytes
          ? new File([screenshotBytes], `${name}.png`, { type })
          : undefined,
      },
    ],
  });
  return uploaded;
}

// A server that is failing, a network that is down and an expired session all
// deserve another pass; anything else the server answers with is its verdict.
const RETRYABLE_STATUSES = new Set([401, 408, 425, 429]);

/**
 * Why the server refused this asset for good, if it did.
 *
 * Returns:
 *   The reason to show the player, or null when the attempt is worth repeating.
 */
function permanentRefusal(error: unknown): string | null {
  if (!axios.isAxiosError(error) || !error.response) return null;
  const { status } = error.response;
  if (status >= 500 || RETRYABLE_STATUSES.has(status)) return null;
  // The interceptor has already fetched a fresh token for this one.
  if (isCsrfFailure(error)) return null;
  return errorMessage(error);
}

// A row the server has answered for, taken or refused, is no longer owed.
async function settle(entry: StoredAsset): Promise<SyncedAsset> {
  accepted.add(entry.id);
  await pendingAssetStore.clear(entry.id);
  return {
    kind: entry.kind,
    romId: entry.romId,
    name: entry.romName,
    cover: entry.cover,
  };
}

/**
 * Args:
 *   send: The pass's sender, which chains pushes held on the same base.
 *
 * Returns:
 *   The asset when the server made a snapshot of it or refused it for good.
 *   Null when the push failed and the asset stays held, or when the server
 *   already had it.
 */
async function uploadPendingAsset(
  entry: StoredAsset,
  send: ReturnType<typeof heldPushSender>,
): Promise<SyncedAsset | DroppedAsset | null> {
  if (!entry.held) {
    await pendingAssetStore.clear(entry.id);
    return null;
  }

  try {
    const outcome = await send(entry.held);
    const settled = await settle(entry);
    return madeSnapshot(outcome) ? settled : null;
  } catch (error) {
    const reason = permanentRefusal(error);
    if (reason) return { ...(await settle(entry)), reason };
    console.error("Pending asset sync failed", error);
    return null;
  }
}

/** An asset the server has just taken, named so the toast can say which game. */
export interface SyncedAsset {
  kind: PendingAssetKind;
  romId: number;
  name: string;
  cover?: string | null | undefined;
}

/** One the server refused for good, and dropped from the browser. */
export interface DroppedAsset extends SyncedAsset {
  reason: string;
}

export interface PendingSyncResult {
  synced: SyncedAsset[];
  dropped: DroppedAsset[];
}

/**
 * Hands the server what the browser is still holding.
 *
 * Args:
 *   kinds: What to hand over, for a caller that owns one of them itself.
 *
 * Returns:
 *   What the server took, so their views can refresh and say so, and what it
 *   refused for good, so the player is told why it is gone.
 */
export async function syncPendingAssets(
  kinds: readonly PendingAssetKind[] = ["save", "state"],
): Promise<PendingSyncResult> {
  const synced: SyncedAsset[] = [];
  const dropped: DroppedAsset[] = [];
  const owner = currentUserId();
  const send = heldPushSender();
  // A session still playing pushes its own save; sending it from here would
  // move the channel under that session and branch its next push.
  const claimed = await claimedIds();
  // One row at a time, so a queue of large states is never all in memory.
  for (const { id } of await heldKeys(kinds)) {
    // Signing out mid-pass must not hand the rest to whoever signs in next.
    if (currentUserId() !== owner) break;
    if (claimed.has(id)) continue;
    const entry = await withStore<StoredAsset>("readonly", (store) =>
      store.get(id),
    );
    if (!entry || entry.userId !== owner) continue;
    const outcome = await uploadPendingAsset(entry, send);
    if (!outcome) continue;
    if ("reason" in outcome) dropped.push(outcome);
    else synced.push(outcome);
  }
  return { synced, dropped };
}

/** Whether anything of these kinds is still owed. */
export async function hasPendingAssets(
  kinds: readonly PendingAssetKind[] = ["save", "state"],
): Promise<boolean> {
  return (await heldKeys(kinds)).length > 0;
}
