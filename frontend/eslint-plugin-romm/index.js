// @ts-check
import lazyLoadingBeforeSrc from "./rules/lazy-loading-before-src.js";
import noColorLiteral from "./rules/no-color-literal.js";
import noDoubleCast from "./rules/no-double-cast.js";
import noDynamicMdiName from "./rules/no-dynamic-mdi-name.js";
import noLayoutMediaQuery from "./rules/no-layout-media-query.js";
import noPrivateRouteImport from "./rules/no-private-route-import.js";
import noRedundantMockReset from "./rules/no-redundant-mock-reset.js";
import noSafeAreaEnv from "./rules/no-safe-area-env.js";
import noUnscopedLocalStorage from "./rules/no-unscoped-local-storage.js";

/** @type {import("eslint").ESLint.Plugin} */
export default {
  meta: { name: "eslint-plugin-romm" },
  rules: {
    "lazy-loading-before-src": lazyLoadingBeforeSrc,
    "no-color-literal": noColorLiteral,
    "no-double-cast": noDoubleCast,
    "no-dynamic-mdi-name": noDynamicMdiName,
    "no-layout-media-query": noLayoutMediaQuery,
    "no-private-route-import": noPrivateRouteImport,
    "no-redundant-mock-reset": noRedundantMockReset,
    "no-safe-area-env": noSafeAreaEnv,
    "no-unscoped-local-storage": noUnscopedLocalStorage,
  },
};
