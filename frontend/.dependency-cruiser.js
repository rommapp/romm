/** @type {import("dependency-cruiser").IConfiguration} */
export default {
  forbidden: [],
  options: {
    doNotFollow: { path: "node_modules" },
    includeOnly: "^src",
    tsPreCompilationDeps: true,
    tsConfig: { fileName: "tsconfig.app.json" },
    enhancedResolveOptions: {
      extensions: [".ts", ".vue", ".js", ".d.ts"],
    },
  },
};
