/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * One game of the chosen collection, as the in-session picker lists it.
 */
export type SwapCandidateSchema = {
    rom_id: number;
    name: string;
    platform: string;
    path_cover_small?: (string | null);
    swappable: boolean;
    reason?: (string | null);
};

