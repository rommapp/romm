/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { AppDataEntrySchema } from './AppDataEntrySchema';
export type AppDataUsageSchema = {
    entries: Array<AppDataEntrySchema>;
    /**
     * The bytes the user's values take up in total.
     */
    used_bytes: number;
    /**
     * The most the user's values may take up in total.
     */
    max_bytes: number;
    /**
     * The largest one value may be.
     */
    max_value_bytes: number;
};

