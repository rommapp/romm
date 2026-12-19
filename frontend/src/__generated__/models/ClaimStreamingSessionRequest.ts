/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ClaimStreamingSessionRequest = {
    rom_id: number;
    state_id?: (number | null);
    save_id?: (number | null);
    channel_id?: (string | null);
    snapshot_id?: (number | null);
    memory_card_id?: (number | null);
    card_import?: ('adopt' | 'discard' | null);
    disc_file_id?: (number | null);
    multiplayer?: boolean;
};

