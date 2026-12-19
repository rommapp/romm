/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { RomMediaSchema } from './RomMediaSchema';
export type RomMediaSetSchema = {
    rom_id: number;
    /**
     * The combined size of the files in `media`.
     */
    total_bytes: number;
    /**
     * The rom's media files that are on disk, in source priority order.
     */
    media: Array<RomMediaSchema>;
};

