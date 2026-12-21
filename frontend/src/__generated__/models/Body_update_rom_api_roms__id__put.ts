/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { RomUpdateForm } from './RomUpdateForm';
export type Body_update_rom_api_roms__id__put = (RomUpdateForm & {
    /**
     * Custom artwork to set as cover.
     */
    artwork?: (Blob | null);
    /**
     * An image, or a video for `video`, to put in the rom's platform media folder as its `media_type` artwork, ahead of every metadata provider's.
     */
    media_file?: (Blob | null);
});

