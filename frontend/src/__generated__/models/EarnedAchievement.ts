/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type EarnedAchievement = {
    /**
     * The badge name. Several achievements can share one, so use `ra_id` to identify an achievement.
     * @deprecated
     */
    id: string;
    ra_id?: number;
    title?: string;
    badge_url?: string;
    date: string;
    date_hardcore?: string;
};

