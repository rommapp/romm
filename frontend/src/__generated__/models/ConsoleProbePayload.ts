/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ConsoleProbePayload = {
    /**
     * The kind of console to test.
     */
    client: 'ps3' | 'ps4';
    /**
     * The console's address, which must be on the local network and in the server's `SYNC_CONSOLE_HOSTS`.
     */
    ip_address: string;
    /**
     * The FTP port. If left out, the console's default port is used.
     */
    ftp_port?: (number | null);
};

