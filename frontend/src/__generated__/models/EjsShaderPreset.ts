/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
import type { EjsShaderFile } from './EjsShaderFile';
import type { EjsShaderResource } from './EjsShaderResource';
/**
 * A preset in the object form EmulatorJS writes to /shader/ when it is selected.
 */
export type EjsShaderPreset = {
    shader: EjsShaderFile;
    resources: Array<EjsShaderResource>;
};

