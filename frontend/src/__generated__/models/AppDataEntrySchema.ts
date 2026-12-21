/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type AppDataEntrySchema = {
    /**
     * The app's namespace, such as its client id.
     */
    namespace: string;
    /**
     * The value's name within the namespace.
     */
    key: string;
    size_bytes: number;
    /**
     * The MD5 of the value, also sent as its ETag.
     */
    content_hash: string;
    updated_at: string;
};

