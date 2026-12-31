/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { IGDBAgeRating } from './IGDBAgeRating';
import type { IGDBMetadataMultiplayerMode } from './IGDBMetadataMultiplayerMode';
import type { IGDBMetadataPlatform } from './IGDBMetadataPlatform';
import type { RelatedGame } from './RelatedGame';
export type RomIGDBMetadata = {
    hero_url?: (string | null);
    hero_path?: (string | null);
    total_rating?: (string | null);
    total_rating_count?: (number | null);
    aggregated_rating?: (string | null);
    first_release_date?: (number | null);
    youtube_video_id?: (string | null);
    genres?: Array<string>;
    keywords?: Array<string>;
    themes?: Array<string>;
    player_perspectives?: Array<string>;
    franchises?: Array<string>;
    alternative_names?: Array<string>;
    collections?: Array<string>;
    companies?: Array<string>;
    publishers?: Array<string>;
    developers?: Array<string>;
    game_modes?: Array<string>;
    age_ratings?: Array<IGDBAgeRating>;
    platforms?: Array<IGDBMetadataPlatform>;
    multiplayer_modes?: Array<IGDBMetadataMultiplayerMode>;
    player_count?: string;
    expansions?: Array<RelatedGame>;
    dlcs?: Array<RelatedGame>;
    remasters?: Array<RelatedGame>;
    remakes?: Array<RelatedGame>;
    expanded_games?: Array<RelatedGame>;
    ports?: Array<RelatedGame>;
    similar_games?: Array<RelatedGame>;
};

