/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { RAProgression } from './RAProgression';
import type { Role } from './Role';
import type { SteamProgression } from './SteamProgression';
export type UserSchema = {
    id: number;
    username: string;
    email: (string | null);
    /**
     * Whether the user can sign in.
     */
    enabled: boolean;
    role: Role;
    permission_group_id?: (number | null);
    oauth_scopes: Array<string>;
    has_password: boolean;
    email_managed_by_oidc: boolean;
    avatar_path: string;
    last_login: (string | null);
    last_active: (string | null);
    ra_username?: (string | null);
    ra_progression?: (RAProgression | null);
    steam_id?: (string | null);
    steam_persona_name?: (string | null);
    steam_progression?: (SteamProgression | null);
    /**
     * True when the user has linked a RetroAchievements account. The stored login is never sent.
     */
    ra_login_stored?: boolean;
    ui_settings?: (Record<string, any> | null);
    /**
     * The ID of the device making the request, when there is one.
     */
    current_device_id?: (string | null);
    created_at: string;
    updated_at: string;
};

