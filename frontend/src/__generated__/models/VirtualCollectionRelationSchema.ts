/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { IGDBCollectionRelationType } from './IGDBCollectionRelationType';
/**
 * A virtual collection linked to another by an IGDB relation.
 */
export type VirtualCollectionRelationSchema = {
    /**
     * The ID of the related virtual collection, as returned by `GET /collections/virtual`.
     */
    id: string;
    name: string;
    /**
     * How the two are related: `subseries`, `spin_off_series` or `story_arc`.
     */
    relation_type: IGDBCollectionRelationType;
    /**
     * The number of roms in the related collection that the caller can see.
     */
    rom_count: number;
};

