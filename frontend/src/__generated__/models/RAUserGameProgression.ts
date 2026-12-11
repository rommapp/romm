/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { EarnedAchievement } from './EarnedAchievement';
export type RAUserGameProgression = {
    rom_ra_id: (number | null);
    max_possible: (number | null);
    num_awarded: (number | null);
    num_awarded_hardcore: (number | null);
    most_recent_awarded_date?: (string | null);
    highest_award_kind?: (string | null);
    title?: (string | null);
    /**
     * Path on media.retroachievements.org, such as /Images/047227.png.
     */
    image_icon?: (string | null);
    earned_achievements: Array<EarnedAchievement>;
};

