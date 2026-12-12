// @ts-check

// Each pairs with a vitest.config.ts option that already runs it before every test.
const CONFIGURED = new Map([
  ["clearAllMocks", "clearMocks"],
  ["restoreAllMocks", "restoreMocks"],
  ["unstubAllGlobals", "unstubGlobals"],
  ["unstubAllEnvs", "unstubEnvs"],
]);
const PER_TEST_HOOKS = new Set(["beforeEach", "afterEach"]);

/**
 * @param {import("estree").Node} node
 * @returns {string | null}
 */
function viMethod(node) {
  if (
    node.type === "MemberExpression" &&
    !node.computed &&
    node.object.type === "Identifier" &&
    node.object.name === "vi" &&
    node.property.type === "Identifier" &&
    CONFIGURED.has(node.property.name)
  ) {
    return node.property.name;
  }
  return null;
}

/**
 * @param {import("estree").Node | null | undefined} node
 * @returns {boolean}
 */
function isPerTestHook(node) {
  return (
    node?.type === "CallExpression" &&
    node.callee.type === "Identifier" &&
    PER_TEST_HOOKS.has(node.callee.name)
  );
}

/** @type {import("eslint").Rule.RuleModule} */
export default {
  meta: {
    type: "suggestion",
    docs: {
      description:
        "Disallow per-test hooks that clear, restore or unstub what the Vitest config already resets before every test.",
    },
    schema: [],
    messages: {
      redundant:
        "`vi.{{name}}()` in a per-test hook repeats `{{option}}` in vitest.config.ts: remove it.",
    },
  },
  create(context) {
    /**
     * @param {import("estree").Node} node
     * @param {string} name
     */
    function report(node, name) {
      context.report({
        node,
        messageId: "redundant",
        data: { name, option: CONFIGURED.get(name) ?? "" },
      });
    }

    return {
      CallExpression(node) {
        // afterEach(vi.restoreAllMocks)
        if (isPerTestHook(node)) {
          const [callback] = node.arguments;
          const name = callback && viMethod(callback);
          if (callback && name) report(callback, name);
          return;
        }
        const name = viMethod(node.callee);
        if (!name) return;
        // Only a call made directly in the hook's callback, not in a helper or a nested callback.
        const fn = context.sourceCode
          .getAncestors(node)
          .findLast(
            (ancestor) =>
              ancestor.type === "ArrowFunctionExpression" ||
              ancestor.type === "FunctionExpression",
          );
        // @ts-expect-error ESLint sets `parent` on every node
        if (fn && isPerTestHook(fn.parent)) report(node, name);
      },
    };
  },
};
