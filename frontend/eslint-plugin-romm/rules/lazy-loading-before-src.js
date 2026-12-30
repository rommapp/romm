// @ts-check

const SOURCES = new Set(["src", "srcset"]);

/**
 * The attribute a template node sets, for both `name="x"` and `:name="x"`.
 * @param {any} attribute
 * @returns {string | null}
 */
function attributeName(attribute) {
  if (!attribute.directive) return attribute.key.name;
  if (attribute.key.name.name !== "bind") return null;
  const argument = attribute.key.argument;
  return argument?.type === "VIdentifier" ? argument.name : null;
}

/** @type {import("eslint").Rule.RuleModule} */
export default {
  meta: {
    type: "problem",
    docs: {
      description:
        "Require `loading` before `src` and `srcset`; Vue sets attributes in template order, and WebKit starts the download as soon as it sees a source.",
    },
    schema: [],
    messages: {
      order:
        "Put `loading` before `{{source}}`: Safari ignores lazy loading on an element that already has its source.",
    },
  },
  create(context) {
    const services = context.sourceCode.parserServices;
    if (!services?.defineTemplateBodyVisitor) return {};
    return services.defineTemplateBodyVisitor({
      /** @param {any} node */
      VStartTag(node) {
        if (!["img", "iframe"].includes(node.parent.rawName)) return;
        const names = node.attributes.map(attributeName);
        const loading = names.indexOf("loading");
        const source = names.findIndex((/** @type {string | null} */ name) =>
          SOURCES.has(name ?? ""),
        );
        if (loading === -1 || source === -1 || loading < source) return;
        context.report({
          node: node.attributes[loading],
          messageId: "order",
          data: { source: names[source] },
        });
      },
    });
  },
};
