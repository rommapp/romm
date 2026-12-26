/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { NetplayMode } from './NetplayMode';
export type RoomsResponse = {
    room_name: string;
    current: number;
    max: number;
    player_name: string;
    hasPassword: boolean;
    mode: NetplayMode;
    core: (string | null);
    link: boolean;
};

