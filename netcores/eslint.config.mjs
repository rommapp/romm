// No imports: this folder has no packages of its own to resolve.
const nodeGlobals = Object.fromEntries(
  [
    "Buffer",
    "console",
    "fetch",
    "performance",
    "process",
    "setTimeout",
    "URL",
  ].map((name) => [name, "readonly"]),
);

// synctest-gl.mjs hands functions to a page.
const browserGlobals = { document: "readonly", MessageChannel: "readonly" };

export default [
  { ignores: ["dist/**", ".work/**"] },
  {
    files: ["**/*.mjs"],
    languageOptions: { globals: { ...nodeGlobals, ...browserGlobals } },
    rules: {
      eqeqeq: "error",
      "no-undef": "error",
      "no-unreachable": "error",
      "no-unused-vars": "error",
      "prefer-const": "error",
    },
  },
];
