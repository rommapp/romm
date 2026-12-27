import type { SaveSchema, SnapshotSchema } from "@/__generated__";
import {
  sessionTarget,
  sendPushOnUnload,
  SnapshotSession,
  type SnapshotContent,
} from "@/islands/snapshots/session";
import {
  saveApi,
  sessionSaveFile,
  sessionScreenshotFile,
} from "@/services/api/save";
import pendingAssetStore, {
  claimPendingAsset,
  pendingAssetId,
} from "@/services/pending-asset";
import type { DetailedRom } from "@/stores/roms";
import { bytesEqual } from "@/utils/saveSync/hash";

/** The save a session starts from, and the slot its progress is stored in. */
export interface SaveChoice {
  save: SaveSchema | null;
  snapshot: SnapshotSchema | null;
  slot: string;
}

/** How a write went: on the server, kept in this browser for later, or lost. */
export type WriteOutcome = "synced" | "kept" | "lost";

/** The battery save of one game of this player's, read from RomM and written back. */
export class BatterySave {
  private readonly rom: DetailedRom;
  private readonly choice: SaveChoice;
  private readonly session: SnapshotSession | null;
  private readonly pendingId: string;
  private readonly releasePending: () => void;
  /** What the server holds or the game booted with, which needs no storing. */
  private synced: Uint8Array | null = null;
  private queue: Promise<unknown> = Promise.resolve();

  constructor(
    rom: DetailedRom,
    core: string,
    choice: SaveChoice,
    deviceId?: string,
  ) {
    this.rom = rom;
    this.choice = choice;
    const target = sessionTarget({ rom, core, ...choice });
    this.session = target ? new SnapshotSession(target, deviceId) : null;
    this.pendingId = pendingAssetId(rom.id);
    this.releasePending = claimPendingAsset(this.pendingId);
  }

  /** Downloads the chosen save, or resolves to null without one. */
  async read(): Promise<Uint8Array<ArrayBuffer> | null> {
    const { save } = this.choice;
    if (!save) return null;
    const { data } = await saveApi.get<ArrayBuffer>(
      save.download_path.replace("/api", ""),
      { responseType: "arraybuffer" },
    );
    return new Uint8Array(data);
  }

  /** Takes the save the game booted with as the starting point. */
  baseline(bytes: Uint8Array | null): void {
    this.synced = bytes;
  }

  private hasChanges(bytes: Uint8Array): boolean {
    return !bytesEqual(bytes, this.synced);
  }

  /**
   * Stores `bytes` as the newest save, unless the server has them already. Queued
   * at once, so `settled` waits for a screenshot still being taken.
   */
  write(
    bytes: Uint8Array<ArrayBuffer>,
    screenshot?: Promise<ArrayBuffer | undefined>,
  ): Promise<WriteOutcome | null> {
    const job = this.queue.then(async () => {
      if (!this.session || !this.hasChanges(bytes)) return null;
      const content = this.content(bytes, await screenshot);
      // Kept before the attempt, so a dropped connection cannot lose it.
      const kept = await pendingAssetStore.write({
        id: this.pendingId,
        kind: "save",
        romId: this.rom.id,
        romName: this.rom.name ?? this.rom.fs_name_no_ext,
        cover: this.rom.path_cover_small,
        held: this.session.hold(content),
        capturedAt: Date.now(),
      });
      try {
        await this.session.push(content);
      } catch (error) {
        console.error("Storing the netplay save failed", error);
        return kept ? "kept" : "lost";
      }
      this.synced = bytes;
      await pendingAssetStore.clear(this.pendingId);
      return "synced";
    });
    this.queue = job.catch(() => undefined);
    return job;
  }

  /** Sends `bytes` while the page is closing. */
  writeOnUnload(bytes: Uint8Array<ArrayBuffer>): void {
    if (!this.session || !this.hasChanges(bytes)) return;
    sendPushOnUnload(this.session.build(this.content(bytes)));
  }

  /** Resolves once every write so far has succeeded or failed. */
  async settled(): Promise<void> {
    await this.queue;
  }

  close(): void {
    void this.queue.then(this.releasePending);
  }

  private content(
    bytes: Uint8Array<ArrayBuffer>,
    screenshot?: ArrayBuffer,
  ): SnapshotContent {
    const file = bytes.slice().buffer;
    return {
      kind: "save",
      save: {
        bytes: file,
        fileName: sessionSaveFile(this.rom, null, file).name,
        screenshot,
        screenshotName: screenshot
          ? sessionScreenshotFile(this.rom, null, screenshot).name
          : undefined,
      },
    };
  }
}
