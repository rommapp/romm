/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type RomLocksSummary = {
    /**
     * The number of roms covered.
     */
    total: number;
    /**
     * The number of covered roms that lock each field.
     */
    locked: Record<string, number>;
};

