import type { RomFileSchema } from "@/__generated__";
import type { SimpleRom } from "@/app/stores/roms";

/** Build the `/api` path that serves a ROM's content.
 *  `purpose: "play"` marks a player's fetch, which is logged as a player load.
 *  `format` asks for a single file in that format, converting it if needed. */
export function getDownloadPath({
  rom,
  fileIDs = [],
  purpose,
  format,
}: {
  rom: SimpleRom;
  fileIDs?: number[];
  purpose?: "play";
  format?: string | undefined;
}) {
  const queryParams = new URLSearchParams();
  if (fileIDs.length > 0) {
    queryParams.append("file_ids", fileIDs.join(","));
  }
  if (purpose) {
    queryParams.append("purpose", purpose);
  }
  if (format) {
    queryParams.append("format", format);
  }
  const queryString = queryParams.toString();

  const selectedFile =
    fileIDs.length === 1
      ? rom.files?.find((f) => f.id === fileIDs[0])
      : undefined;
  const nestedFile =
    fileIDs.length === 0 &&
    rom.has_nested_single_file &&
    rom.files?.length === 1
      ? rom.files[0]
      : undefined;
  const contentFile = selectedFile ?? nestedFile;
  // One path segment, so it is encoded here and never again: callers that
  // prepend an origin must not re-encode. A bare `#` or `%` in a name would
  // otherwise truncate the URL or survive as a literal in the zip's name.
  const contentName = encodeURIComponent(
    contentFile ? contentFile.file_name : rom.fs_name,
  );

  return `/api/roms/${rom.id}/content/${contentName}${
    queryString ? `?${queryString}` : ""
  }`;
}

/** The one file this rom resolves to on disk, or null when it resolves to
 *  several and the endpoint builds an archive instead. */
export function getSoleRomFile(rom: SimpleRom): RomFileSchema | null {
  const files = rom.files ?? [];
  return files.length === 1 ? files[0]! : null;
}

export function getDownloadLink({
  rom,
  fileIDs = [],
  format,
}: {
  rom: SimpleRom;
  fileIDs?: number[];
  format?: string | undefined;
}) {
  return `${window.location.origin}${getDownloadPath({ rom, fileIDs, format })}`;
}
