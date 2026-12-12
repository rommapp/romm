/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type RomMediaSchema = {
    /**
     * The kind of media: a `MetadataMediaType` value, `cover_large` or `cover_small`, or `image` or `video` for a library file.
     */
    type: string;
    /**
     * Where the file came from: a metadata source (`ss`, `gamelist` or `launchbox`), `romm` for the rom's own cover, manual and screenshots, or `library` for a file next to the rom.
     */
    source: string;
    /**
     * The server path the file is served from.
     */
    path: string;
    size_bytes: number;
    /**
     * The file's extension, in lowercase.
     */
    format: (string | null);
    /**
     * When the file last changed on disk. Library files report the time of their last scan.
     */
    modified_at: (string | null);
    /**
     * The disc that per-disc art shows.
     */
    disc: (number | null);
    /**
     * The screenshot's position among the rom's screenshots.
     */
    index: (number | null);
    /**
     * The id of the rom file that a library entry comes from.
     */
    file_id: (number | null);
    /**
     * The MD5 hash of a library file, when the scan computed one.
     */
    md5: (string | null);
    /**
     * Whether RomM shows a different copy in this file's place, or doesn't show this kind of media from this source at all.
     */
    shadowed: boolean;
};

