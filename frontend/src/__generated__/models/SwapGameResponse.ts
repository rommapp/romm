/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * The room now runs the next game, at the same stream URL as before.
 */
export type SwapGameResponse = {
    status: string;
    platform: string;
    container: string;
    rom_id: number;
    rom_name: string;
    resume?: (boolean | null);
};

