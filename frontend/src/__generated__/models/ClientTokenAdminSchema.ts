/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ClientTokenAdminSchema = {
    id: number;
    name: string;
    scopes: Array<string>;
    enabled: boolean;
    expires_at: (string | null);
    last_used_at: (string | null);
    created_at: string;
    user_id: number;
    device_id?: (string | null);
    username: string;
    user_avatar_path: string;
    user_updated_at: string;
};

