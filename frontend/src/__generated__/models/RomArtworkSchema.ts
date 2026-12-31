/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type RomArtworkSchema = {
    /**
     * The slot the file fills: `cover`, `hero` for a wide banner (the `fanart` file when no provider has one), a provider slot such as `box3d`, `physical_disc2` for a later disc's art, or `file` for a library file.
     */
    slot: string;
    /**
     * The URL to load the file from, versioned so a changed file isn't served from cache.
     */
    url: string;
    is_video?: boolean;
    /**
     * The disc that per-disc art shows.
     */
    disc?: (number | null);
    /**
     * The id of the rom file that a library entry comes from.
     */
    file_id?: (number | null);
    /**
     * The name of the rom file that a library entry comes from.
     */
    file_name?: (string | null);
    /**
     * Whether the file comes from the platform's media folders rather than a metadata provider.
     */
    is_override?: boolean;
};

