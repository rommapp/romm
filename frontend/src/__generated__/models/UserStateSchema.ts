/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { ScreenshotSchema } from './ScreenshotSchema';
/**
 * A state enriched with its owner's username, for the community (My /
 * Community) view. Mirrors UserScreenshotSchema.
 */
export type UserStateSchema = {
    /**
     * The ID of the sync channel this was pushed to. Null for a backup that the user manages themselves.
     */
    channel_id?: (string | null);
    /**
     * MD5 of the file's bytes, or for a zip, of its sorted `name:md5` entry lines. Null for a file never hashed.
     */
    content_hash?: (string | null);
    is_favorite?: boolean;
    /**
     * The owner's free-text labels.
     */
    labels?: Array<string>;
    id: number;
    rom_id: number;
    user_id: number;
    /**
     * The file name, extension included.
     */
    file_name: string;
    /**
     * The file name without its extension or any tags in parentheses or brackets.
     */
    file_name_no_tags: string;
    file_name_no_ext: string;
    file_extension: string;
    /**
     * The folder holding the file.
     */
    file_path: string;
    file_size_bytes: number;
    full_path: string;
    download_path: string;
    missing_from_fs: boolean;
    created_at: string;
    updated_at: string;
    emulator: (string | null);
    /**
     * The libretro core that wrote the state.
     */
    core?: (string | null);
    is_public?: boolean;
    screenshot: (ScreenshotSchema | null);
    origin_device_id?: (string | null);
    /**
     * ID of the saves archive filed at the same streaming exit, restored on resume.
     */
    save_id?: (number | null);
    username: string;
    user_avatar_path?: string;
    user_updated_at?: (string | null);
};

