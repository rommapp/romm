/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { LockableField } from './LockableField';
export type RomLocksUpdate = {
    /**
     * The fields to lock or unlock.
     */
    fields: Array<LockableField>;
    /**
     * True locks the fields, false unlocks them.
     */
    locked: boolean;
    /**
     * The roms to change. With neither this nor `platform_id`, every rom in the library changes.
     */
    rom_ids?: (Array<number> | null);
    /**
     * The platform whose roms change.
     */
    platform_id?: (number | null);
};

