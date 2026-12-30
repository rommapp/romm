import eslint from "@eslint/js";
import { vueTsConfigs, withVueTs } from "@vue/eslint-config-typescript";
import prettierConfig from "eslint-config-prettier/flat";
import { createTypeScriptImportResolver } from "eslint-import-resolver-typescript";
import importX from "eslint-plugin-import-x";
import vue from "eslint-plugin-vue";
import vuea11y from "eslint-plugin-vuejs-accessibility";
import globals from "globals";
import romm from "./eslint-plugin-romm/index.js";
import e2eConfig from "./eslint.e2e.config.js";

// Heavy modules that belong in a lazy chunk; add the next one here.
const heavyImports = [
  {
    group: ["md-editor-v3", "md-editor-v3/**"],
    allowTypeImports: true,
    message:
      "md-editor-v3 is heavy; render it through @/app/components/shared/asyncMarkdown.",
  },
  {
    group: [
      "**/markdownPreview",
      "**/markdownEditor",
      "**/MarkdownViewer.vue",
      "**/mdeditor",
    ],
    allowTypeImports: true,
    message:
      "This module bundles md-editor-v3; import it only from a lazy chunk.",
  },
];

const libZone = {
  target: "./src/lib",
  from: "./src",
  except: ["./lib"],
  message:
    "lib/ imports only from lib/. Pass in what it needs, or move this file out of lib/.",
};

const romTypes = [
  "SimpleRom",
  "DetailedRom",
  "SimpleRomSchema",
  "DetailedRomSchema",
];
const romCastTypes = [
  ...romTypes,
  "RomFileSchema",
  "RomUserSchema",
  "RomMetadataSchema",
];
const platformCastTypes = ["Platform", "PlatformSchema"];
const modelCastTypes = [
  "User",
  "UserSchema",
  "Collection",
  "CollectionSchema",
  "SaveSchema",
  "StateSchema",
  "AuditEventSchema",
];

/** @param {string[]} names */
const anyOf = (names) => `/^(${names.join("|")})$/`;

const romCastRule = {
  selector: `TSAsExpression:matches([typeAnnotation.typeName.name=${anyOf(romCastTypes)}], [typeAnnotation.elementType.typeName.name=${anyOf([...romTypes, "RomFileSchema"])}], [typeAnnotation.objectType.typeName.name=${anyOf(romTypes)}])`,
  message:
    "Build ROM fixtures with romFixture or detailedRomFixture from @/app/utils/rom.fixtures instead of a cast.",
};

const platformCastRule = {
  selector: `TSAsExpression[typeAnnotation.typeName.name=${anyOf(platformCastTypes)}]`,
  message:
    "Build platform fixtures with platformFixture from @/app/utils/platform.fixtures instead of a cast.",
};

// Only object literals: reading a value back as one of these types is fine.
const objectLiteralCast =
  ":matches(TSAsExpression[expression.type='ObjectExpression'], TSAsExpression[expression.expression.type='ObjectExpression'])";

const modelCastRule = {
  selector: `${objectLiteralCast}[typeAnnotation.typeName.name=${anyOf(modelCastTypes)}]`,
  message:
    "Build users, collections, saves, states and audit events with their fixtures (userFixture, collectionFixture, saveFixture, stateFixture, makeAuditEvent) instead of casting an object literal.",
};

// Every API type without a rule above that names its fixture.
const typesWithFixtureRule = [
  ...romCastTypes,
  ...platformCastTypes,
  ...modelCastTypes,
];
const otherApiType = `/^(SearchRom|(?!(${typesWithFixtureRule.join("|")})$)\\w+Schema)$/`;
const schemaCastRule = {
  selector: `${objectLiteralCast}:matches([typeAnnotation.typeName.name=${otherApiType}], [typeAnnotation.objectType.typeName.name=${otherApiType}])`,
  message:
    "Build API objects with a fixture, a typed variable or `satisfies` instead of casting an object literal, so a missing field fails the typecheck.",
};

// Tests written before romm/no-double-cast. Drop a file once its casts are gone.
const doubleCastTests = [
  "src/app/_rom/SaveDataTab/UploadAssetDialog.test.ts",
  "src/app/_rom/_pico8/pico8Input.test.ts",
  "src/app/_rom/_pico8/pico8Runtime.test.ts",
  "src/app/_rom/_ruffle/Ruffle.test.ts",
  "src/app/_server-stats/PlatformsStatsSection.test.ts",
  "src/app/_stream/_desktop/Desktop.test.ts",
  "src/app/components/Gallery/BackToTopButton.test.ts",
  "src/app/components/GameDetails/YoutubeEmbed.test.ts",
  "src/app/islands/netplay/runtime.test.ts",
  "src/app/islands/streaming/api.test.ts",
  "src/app/islands/streaming/components/StreamSavePicker.test.ts",
  "src/app/islands/streaming/store.test.ts",
  "src/app/islands/streaming/views/Stream.test.ts",
  "src/app/utils/smartCollectionCriteria.test.ts",
  "src/lib/utils/autofocus.test.ts",
  "test/playerIsolationHeaders.test.ts",
  "test/precompress.test.ts",
  "test/withInputModality.test.ts",
];

export default withVueTs(
  eslint.configs.recommended,
  vueTsConfigs.recommendedTypeChecked,
  ...vue.configs["flat/recommended"],
  ...vuea11y.configs["flat/recommended"],
  importX.flatConfigs.recommended,
  importX.flatConfigs.typescript,
  {
    // Only the cycle rule below earns its keep; the rest of the preset
    // re-reports what vue-tsc already catches, at a module graph per rule.
    rules: {
      "import-x/no-unresolved": "off",
      "import-x/named": "off",
      "import-x/namespace": "off",
      "import-x/default": "off",
      "import-x/export": "off",
      "import-x/no-named-as-default": "off",
      "import-x/no-named-as-default-member": "off",
    },
  },
  // Global ignore (object with only `ignores` = applies everywhere).
  {
    ignores: [
      "src/__generated__/**",
      // Build and coverage output: generated, so nothing here is fixable in
      // source. These only take effect in an `ignores`-only config object.
      "dist/**",
      "dist-ssr/**",
      "dev-dist/**",
      "storybook-static/**",
      "coverage/**",
      "e2e/.output/**",
    ],
  },
  {
    ignores: [
      "logs",
      "*.log",
      "npm-debug.log*",
      "yarn-debug.log*",
      "yarn-error.log*",
      "pnpm-debug.log*",
      "lerna-debug.log*",
      "node_modules",
      ".DS_Store",
      "*.local",
      "*.config.js",
      "src/app/plugins/*.d.ts",
    ],
    languageOptions: {
      globals: {
        ...globals.browser,
      },
    },
    rules: {
      "vue/multi-word-component-names": "off",
      "vue/valid-v-slot": "off",
      "vue/no-use-v-if-with-v-for": "off",
      "vue/component-name-in-template-casing": [
        "error",
        "PascalCase",
        {
          registeredComponentsOnly: true,
        },
      ],
      "vue/prop-name-casing": ["error", "camelCase"],
      "vue/attribute-hyphenation": ["error", "always"],
      "@typescript-eslint/no-unused-vars": [
        "error",
        {
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
          caughtErrorsIgnorePattern: "^_",
        },
      ],
    },
  },
  {
    files: [
      "src/app/islands/music/utils/gmeAudioWorklet.js",
      "src/app/_rom/_pico8/pico8AudioWorklet.js",
    ],
    languageOptions: { globals: globals.audioWorklet },
  },
  // Import cycles. The resolver has to be the one that reads tsconfig `paths`,
  // or `@/*` goes unresolved and the rule silently passes.
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    settings: {
      "import-x/resolver-next": [
        createTypeScriptImportResolver({
          project: "./tsconfig.app.json",
          extensions: [".ts", ".d.ts", ".tsx", ".vue", ".js", ".mjs", ".json"],
        }),
      ],
    },
    rules: {
      // Lazy route components make the router reachable from the views it
      // renders; that edge is resolved at runtime, so it is not a real cycle.
      "import-x/no-cycle": [
        "error",
        {
          maxDepth: 15,
          allowUnsafeDynamicCyclicDependency: true,
          ignoreExternal: true,
        },
      ],
    },
  },
  // The md-editor config (raw HTML, XSS filter) runs from the module the bare
  // `md-editor-v3` alias points at; a deep import would skip it.
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    ignores: [
      "src/app/plugins/mdeditor.ts",
      "src/app/plugins/mdeditor-dist.d.ts",
    ],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              // Any subpath except a stylesheet.
              regex: "^md-editor-v3/(?!.*\\.css$)",
              message:
                "Import from md-editor-v3 so the config in src/app/plugins/mdeditor.ts applies.",
            },
          ],
        },
      ],
    },
  },
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    ignores: [
      // The lazy-loaded md-editor modules, the editor's global config, and the
      // view that reaches md-editor only through an async chunk.
      "src/app/plugins/mdeditor*.ts",
      "src/app/components/shared/markdown*.ts",
      "src/app/_rom/MediaTab/MarkdownViewer.vue",
    ],
    rules: {
      "@typescript-eslint/no-restricted-imports": [
        "error",
        { patterns: heavyImports },
      ],
    },
  },
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    ignores: ["**/*.stories.ts", "**/*.test.ts"],
    plugins: { romm },
    rules: { "romm/no-private-route-import": "error" },
  },
  {
    files: ["src/lib/**/*.stories.ts", "src/lib/**/*.test.ts"],
    rules: {
      "import-x/no-restricted-paths": ["error", { zones: [libZone] }],
    },
  },
  // v2 primitives: no stores, services, i18n, emitter, or product domain.
  {
    files: ["src/lib/**/*.ts", "src/lib/**/*.vue"],
    ignores: ["**/*.stories.ts", "**/*.test.ts", "**/*.spec.ts"],
    rules: {
      "@typescript-eslint/no-restricted-imports": [
        "error",
        {
          paths: [
            { name: "pinia", message: "Primitives take state via props." },
            {
              name: "vue-i18n",
              message:
                "Primitives take text via props, slots, or useChromeLabels().",
            },
            { name: "axios", message: "Primitives do not fetch." },
            {
              name: "vue-router",
              importNames: ["useRouter", "useRoute"],
              message: "Primitives accept a RouterLink `to`, not the router.",
            },
          ],
          // Rule options replace, not merge, across blocks, so repeat the heavy list.
          patterns: heavyImports,
        },
      ],
      // Matches resolved files, so every alias and relative spelling is covered.
      "import-x/no-restricted-paths": [
        "error",
        {
          zones: [
            {
              from: ["./src/app/services", "./src/app/stores"],
              message:
                "Primitives do not use services or stores; move this to a shared or feature composite.",
            },
            {
              from: "./src/__generated__",
              message:
                "Backend types are product domain; primitives take generic props.",
            },
            {
              from: "./src/app/types/emitter.d.ts",
              message: "Primitives do not use the emitter.",
            },
            {
              from: "./src/locales",
              message:
                "Primitives take text via props, slots, or useChromeLabels().",
            },
            {
              from: "./src/app/plugins/router.ts",
              message: "Primitives accept a RouterLink `to`, not the router.",
            },
            libZone,
          ].map((zone) => ({ target: "./src/lib", ...zone })),
        },
      ],
    },
  },
  // v2 SFC shape, from the frontend-components skill.
  {
    files: ["src/**/*.vue"],
    rules: {
      "vue/block-lang": ["error", { script: { lang: "ts" } }],
      "vue/component-api-style": ["error", ["script-setup"]],
      "vue/block-order": [
        "error",
        {
          order: ["script", "template", "style[scoped]", "style:not([scoped])"],
        },
      ],
      "vue/define-props-declaration": ["error", "type-based"],
      "vue/define-emits-declaration": ["error", "type-based"],
    },
  },
  // Repo rules without a stock equivalent live in ./eslint-plugin-romm.
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    plugins: { romm },
    rules: {
      "romm/lazy-loading-before-src": "error",
      "romm/no-color-literal": "error",
      "romm/no-dynamic-mdi-name": "error",
      "romm/no-layout-media-query": "error",
      "romm/no-safe-area-env": "error",
    },
  },
  // Stored preferences follow the signed-in user.
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    ignores: [
      "**/*.stories.ts",
      "**/*.test.ts",
      "src/lib/composables/useUserLocalStorage.ts",
    ],
    plugins: { romm },
    rules: { "romm/no-unscoped-local-storage": "error" },
  },
  // The app's vitest project resets mocks, stubs and envs before every test.
  {
    files: ["src/**/*.test.ts"],
    plugins: { romm },
    rules: { "romm/no-redundant-mock-reset": "error" },
  },
  {
    files: ["src/**/*.test.ts", "test/**/*.test.ts"],
    ignores: doubleCastTests,
    plugins: { romm },
    rules: { "romm/no-double-cast": "error" },
  },
  {
    files: ["src/**/*.ts", "src/**/*.vue"],
    ignores: ["**/*.stories.ts", "**/*.test.ts", "src/lib/utils/autofocus.ts"],
    rules: {
      "no-restricted-syntax": [
        "error",
        {
          selector: "CallExpression[callee.property.name='focus']",
          message:
            "Focus through focusFromInput from @/lib/utils/autofocus, so keyboard and gamepad moves show the focus ring.",
        },
        {
          selector:
            "CallExpression[callee.object.name='emitter'][callee.property.name='on']",
          message:
            "Subscribe with useEmitterEvent from @/app/composables/useEmitterEvent, which unsubscribes when the component unmounts.",
        },
      ],
    },
  },
  {
    files: ["src/**/*.test.ts"],
    rules: {
      "no-restricted-syntax": [
        "error",
        romCastRule,
        platformCastRule,
        modelCastRule,
        schemaCastRule,
      ],
    },
  },
  {
    files: ["src/**/*.stories.ts"],
    rules: {
      "no-restricted-syntax": [
        "error",
        romCastRule,
        platformCastRule,
        modelCastRule,
        schemaCastRule,
      ],
    },
  },
  // Typed lint cannot resolve SFC imports or `<script setup generic>`, so
  // component types reach it as `any`: unions with one look redundant and
  // assertions to one look unnecessary, though vue-tsc needs both.
  {
    rules: {
      "@typescript-eslint/no-redundant-type-constituents": "off",
      "@typescript-eslint/no-unnecessary-type-assertion": "off",
    },
  },
  {
    // `expect(obj.method)` reads a spy without calling it.
    files: ["**/*.test.ts"],
    rules: { "@typescript-eslint/unbound-method": "off" },
  },
  // These files read raw `localStorage` keys that hold users' saved settings.
  {
    files: [
      "src/app/_rom/_ejs/EmulatorJSPlayer.vue",
      "src/app/_rom/_ejs/emulatorJSRuntime.ts",
      "src/app/_rom/_ejs/emulatorJSRuntime.test.ts",
    ],
    rules: {
      "@typescript-eslint/no-base-to-string": "off",
      "@typescript-eslint/no-misused-promises": "off",
      "@typescript-eslint/require-await": "off",
      "@typescript-eslint/restrict-template-expressions": "off",
      "@typescript-eslint/unbound-method": "off",
      "no-restricted-syntax": "off",
      "romm/no-unscoped-local-storage": "off",
    },
  },
  // After the base configs, so its exceptions win.
  ...e2eConfig,
  // Keep last: Prettier owns formatting, so this switches off every
  // stylistic rule the two tools would otherwise fight over.
  prettierConfig,
);
