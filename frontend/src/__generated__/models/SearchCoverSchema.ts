/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { CoverResource } from './CoverResource';
export type SearchCoverSchema = {
    provider: 'sgdb' | 'steam' | 'gog';
    name: string;
    resources: Array<CoverResource>;
};

