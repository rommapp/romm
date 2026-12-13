/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * The `streaming:swap-phase` event: how far a game swap has got.
 */
export type SwapPhasePayload = {
    platform: string;
    container: string;
    claimed_at: string;
    phase: 'saving' | 'launching' | 'ready' | 'failed';
    rom_id?: (number | null);
    rom_name?: (string | null);
    detail?: (string | null);
};

