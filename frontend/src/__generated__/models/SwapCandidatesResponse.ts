/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { SwapCandidateSchema } from './SwapCandidateSchema';
/**
 * The chosen collection read live, so a game added mid-session shows up.
 */
export type SwapCandidatesResponse = {
    collection_id: number;
    collection_name: string;
    candidates: Array<SwapCandidateSchema>;
};

