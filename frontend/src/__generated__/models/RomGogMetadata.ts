/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { GogAgeRating } from './GogAgeRating';
import type { GogRelatedGame } from './GogRelatedGame';
export type RomGogMetadata = {
    first_release_date?: number;
    genres?: Array<string>;
    franchises?: Array<string>;
    companies?: Array<string>;
    publishers?: Array<string>;
    developers?: Array<string>;
    game_modes?: Array<string>;
    age_ratings?: Array<GogAgeRating>;
    youtube_video_id?: string;
    total_rating?: number;
    dlcs?: Array<GogRelatedGame>;
    logo_url?: string;
    logo_path?: string;
    features?: Array<string>;
    store_url?: string;
};

