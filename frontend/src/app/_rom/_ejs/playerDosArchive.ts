import { unzipSync } from "fflate";

type OnFile = (name: string, data: Uint8Array) => void;

export interface DosArchiveEmulator {
  getCore(generic?: boolean): string;
  getBaseFileName(force?: boolean): string;
  checkCompression?(
    data: Uint8Array,
    message?: string,
    onFile?: OnFile,
  ): Promise<unknown>;
  downloadGameFile?: unknown;
}

/** The names in a ZIP, or none for anything else. */
function zipEntryNames(data: Uint8Array): string[] {
  const names: string[] = [];
  try {
    unzipSync(data, {
      filter: ({ name }) => {
        names.push(name);
        return false;
      },
    });
  } catch {
    return [];
  }
  return names;
}

// The core boots a .conf as a plain DOSBox setup, which needs its files unpacked.
function isMountable(names: string[]): boolean {
  return (
    names.some((name) => /\.(exe|com|bat)$/i.test(name)) &&
    !names.some((name) => /\.conf$/i.test(name))
  );
}

/** Hands a zipped DOS game to DOSBox Pure whole, which mounts it as drive C. */
export function keepDosArchiveWhole(emulator: DosArchiveEmulator): void {
  // EmulatorJS 4.2.3 (the build with downloadGameFile) unpacks the game and
  // boots its first file, so a readme there leaves the core without a program.
  if (typeof emulator.downloadGameFile !== "function") return;
  if (emulator.getCore(true) !== "dos") return;

  const checkCompression = emulator.checkCompression?.bind(emulator);
  if (!checkCompression) return;
  emulator.checkCompression = async (data, message, onFile) => {
    if (!onFile || !isMountable(zipEntryNames(data))) {
      return checkCompression(data, message, onFile);
    }
    // The core shows this name and keeps the game's progress under it. It also
    // recognises an archive by its extension, which a folder's URL lacks.
    const name = decodeURIComponent(emulator.getBaseFileName(true));
    onFile(/\.zip$/i.test(name) ? name : `${name}.zip`, data);
    return {};
  };
}
