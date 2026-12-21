/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { AppDataEntrySchema } from './AppDataEntrySchema';
export type AppDataUsageSchema = {
    entries: Array<AppDataEntrySchema>;
    /**
     * The total bytes the user's values take up.
     */
    used_bytes: number;
    /**
     * The most bytes the user's values may take up in total.
     */
    max_bytes: number;
    /**
     * The most bytes one value may take up.
     */
    max_value_bytes: number;
};

