/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * One game of the chosen collection, as listed in the in-session picker.
 */
export type SwapCandidateSchema = {
    rom_id: number;
    name: string;
    platform: string;
    path_cover_small?: (string | null);
    swappable: boolean;
    reason?: ('current_game' | 'not_on_this_station' | 'hidden_from_guests' | 'emulator_cannot_swap' | null);
};

