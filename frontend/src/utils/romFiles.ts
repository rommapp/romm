import type { RomFileSchema } from "@/__generated__";
import { FRONTEND_RESOURCES_PATH } from "@/utils";

/** A file name's last extension, lowercased and without the dot ("" when it has none). */
export function fileExtension(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot === -1 ? "" : name.slice(dot + 1).toLowerCase();
}

// Mirrors ARCHIVE_FORMAT_BY_SUFFIX in the backend, longest suffix first.
const ARCHIVE_SUFFIXES = [
  ".tar.gz",
  ".tar.bz2",
  ".tar.xz",
  ".tgz",
  ".tbz2",
  ".txz",
  ".tar",
  ".zip",
  ".gz",
  ".bz2",
  ".xz",
  ".7z",
  ".rar",
];

/** The archive extension a file name ends in, as written, or "" when it has none. */
export function archiveSuffix(name: string): string {
  const lower = name.toLowerCase();
  const suffix = ARCHIVE_SUFFIXES.find((s) => lower.endsWith(s));
  return suffix ? name.slice(-suffix.length) : "";
}

export function romFileUrl(fileId: number, fileName: string): string {
  return `/api/roms/${fileId}/files/content/${encodeURIComponent(fileName)}`;
}

// Keyed on the file's own timestamp: a rescan that replaces the file on disk
// bumps its row without necessarily touching the ROM.
export function versionedRomFileUrl(file: RomFileSchema): string {
  return `${romFileUrl(file.id, file.file_name)}?v=${encodeURIComponent(file.updated_at)}`;
}

// Scraped media is keyed on the ROM's timestamp, which a metadata refresh bumps.
export function versionedResourceUrl(
  path: string,
  romUpdatedAt: string,
): string {
  return `${FRONTEND_RESOURCES_PATH}/${path}?v=${encodeURIComponent(romUpdatedAt)}`;
}

export type DocumentViewerKind = "pdf" | "md" | "text" | "comic";

/** How the Media tab shows a manual or walkthrough. A comic book archive is
 *  only offered for download. */
export function documentViewerKind(name: string): DocumentViewerKind {
  const ext = fileExtension(name);
  if (ext === "cbz" || ext === "cbr") return "comic";
  if (ext === "md") return "md";
  if (ext === "txt" || ext === "html" || ext === "htm") return "text";
  return "pdf";
}
