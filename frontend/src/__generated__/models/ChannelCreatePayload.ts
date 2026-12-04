/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ChannelCreatePayload = {
    /**
     * The ID of the ROM file the channel belongs to.
     */
    rom_file_id?: (number | null);
    /**
     * The ID of a physical game, which has no file. Any other game is named by `rom_file_id`.
     */
    rom_id?: (number | null);
    label: string;
    id?: (string | null);
};

