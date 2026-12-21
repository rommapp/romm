/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type RomLocksScope = {
    /**
     * The roms covered. With neither this nor `platform_id`, every rom in the library is covered.
     */
    rom_ids?: (Array<number> | null);
    /**
     * The platform whose roms are covered.
     */
    platform_id?: (number | null);
};

