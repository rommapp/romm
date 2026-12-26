const nodeGlobals = Object.fromEntries(
  ["Buffer", "console", "performance", "process", "setTimeout", "URL"].map((name) => [
    name,
    "readonly",
  ]),
);

// No imports: this folder has no packages of its own to resolve.
export default [
  { ignores: ["dist/**", ".work/**"] },
  {
    files: ["**/*.mjs"],
    languageOptions: { globals: nodeGlobals },
    rules: {
      eqeqeq: "error",
      "no-undef": "error",
      "no-unreachable": "error",
      "no-unused-vars": "error",
      "prefer-const": "error",
    },
  },
];
