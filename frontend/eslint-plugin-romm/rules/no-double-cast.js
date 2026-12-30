// @ts-check

/**
 * The node inside a cast, which ESLint's own types don't describe.
 *
 * @typedef {{ type: string, expression: { type: string, typeAnnotation?: { type: string } } }} Cast
 */

const CASTS = new Set(["TSAsExpression", "TSTypeAssertion"]);

/** @type {import("eslint").Rule.RuleModule} */
export default {
  meta: {
    type: "problem",
    docs: {
      description:
        "Disallow casting through `unknown`, which turns the type check off for a value.",
    },
    schema: [],
    messages: {
      doubleCast:
        "`as unknown as` hides type errors. Type the value or the mock instead, for example `vi.fn<Signature>()`, `vi.mocked()` or a fixture.",
    },
  },
  create(context) {
    /** @param {import("estree").Node} node */
    function check(node) {
      const { expression } = /** @type {Cast} */ (/** @type {any} */ (node));
      if (
        CASTS.has(expression.type) &&
        expression.typeAnnotation?.type === "TSUnknownKeyword"
      ) {
        context.report({ node, messageId: "doubleCast" });
      }
    }
    return { TSAsExpression: check, TSTypeAssertion: check };
  },
};
