/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * Which of a ROM's states the stream's resume picker offers, by id.
 */
export type StreamStatePicksSchema = {
    native: Array<number>;
    pickable: Array<number>;
    /**
     * The save channel a launch with no pick boots. None when it boots the newest save instead.
     */
    default_channel_id?: (string | null);
};

