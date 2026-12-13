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
     * The console's address, which must be on the local network.
     */
    ip_address: string;
    /**
     * The FTP port. Leave it out to use the console's usual one.
     */
    ftp_port?: (number | null);
};

