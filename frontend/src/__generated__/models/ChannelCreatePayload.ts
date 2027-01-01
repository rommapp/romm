/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
export type ChannelCreatePayload = {
    /**
     * The ID of the ROM file the channel belongs to. A multi-disc game keeps its channels on disc 1, so naming another of its discs or its playlist means disc 1.
     */
    rom_file_id?: (number | null);
    /**
     * The ID of a game without files, such as a physical game or a Steam game imported from a library. Name any other game by one of its files in `rom_file_id`.
     */
    rom_id?: (number | null);
    label: string;
    id?: (string | null);
};

