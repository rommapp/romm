/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { SwapCandidateSchema } from './SwapCandidateSchema';
/**
 * The games of the chosen collection, read fresh on every request.
 */
export type SwapCandidatesResponse = {
    collection_id: number;
    collection_name: string;
    candidates: Array<SwapCandidateSchema>;
};

