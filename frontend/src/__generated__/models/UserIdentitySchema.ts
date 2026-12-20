/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * The caller's identity payload for a platform, which only its owner can read.
 */
export type UserIdentitySchema = {
    platform_id: number;
    /**
     * The name the payload was uploaded under, which its download keeps.
     */
    file_name: string;
    file_size_bytes: number;
    /**
     * The payload's MD5, which changes whenever it is replaced.
     */
    content_hash: string;
    created_at: string;
    updated_at: string;
};

