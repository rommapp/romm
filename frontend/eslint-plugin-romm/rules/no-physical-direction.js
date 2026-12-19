// @ts-check
import { reportAt } from "../utils/report.js";
import { rangeOf, sfcStyleRoots } from "../utils/sfcStyles.js";

const PHYSICAL_PROPS = {
  left: "inset-inline-start",
  right: "inset-inline-end",
  "margin-left": "margin-inline-start",
  "margin-right": "margin-inline-end",
  "padding-left": "padding-inline-start",
  "padding-right": "padding-inline-end",
  "scroll-margin-left": "scroll-margin-inline-start",
  "scroll-margin-right": "scroll-margin-inline-end",
  "scroll-padding-left": "scroll-padding-inline-start",
  "scroll-padding-right": "scroll-padding-inline-end",
  "border-top-left-radius": "border-start-start-radius",
  "border-top-right-radius": "border-start-end-radius",
  "border-bottom-left-radius": "border-end-start-radius",
  "border-bottom-right-radius": "border-end-end-radius",
};
const PHYSICAL_BORDER = /^border-(left|right)(-(width|style|color))?$/;
const PHYSICAL_VALUE_PROPS = new Set(["text-align", "float", "clear"]);
const PHYSICAL_VALUE = /^(left|right)$/i;
const PHYSICAL_TOKEN = /var\(\s*--r-safe-[lr]\s*[,)]/;
// A comment right before the declaration, e.g. `/* physical: d-pad */`.
const EXEMPTION = /^physical:\s*\S/;

/**
 * @param {string} prop
 * @returns {string | undefined}
 */
function logicalFor(prop) {
  if (prop in PHYSICAL_PROPS)
    return PHYSICAL_PROPS[/** @type {keyof typeof PHYSICAL_PROPS} */ (prop)];
  const border = prop.match(PHYSICAL_BORDER);
  if (border)
    return `border-inline-${border[1] === "left" ? "start" : "end"}${border[2] ?? ""}`;
  return undefined;
}

/** @type {import("eslint").Rule.RuleModule} */
export default {
  meta: {
    type: "problem",
    docs: {
      description:
        "Disallow physical left/right CSS in SFC styles so the layout mirrors under dir=rtl; use logical properties.",
    },
    schema: [],
    messages: {
      physicalProp:
        "`{{prop}}` does not mirror in right-to-left languages: use `{{logical}}`, or put `/* physical: <reason> */` on the line before.",
      physicalValue:
        "`{{prop}}: {{value}}` does not mirror in right-to-left languages: use `{{logical}}`, or put `/* physical: <reason> */` on the line before.",
      dirSelector:
        "`:dir()` is compiled to a `:lang()` list, so it ignores a nested `dir`: multiply by `var(--r-inline-sign)` instead.",
      physicalToken:
        "`{{prop}}` is logical but `--r-safe-l`/`--r-safe-r` are physical: use `--r-safe-s`/`--r-safe-e`.",
    },
  },
  create(context) {
    return {
      Program() {
        for (const block of sfcStyleRoots(context)) {
          block.root.walkRules((rule) => {
            const at = rule.selector.indexOf(":dir(");
            if (at !== -1)
              reportAt(context, rangeOf(block, rule)[0] + at, 5, "dirSelector");
          });
          block.root.walkDecls((decl) => {
            const previous = decl.prev();
            if (previous?.type === "comment" && EXEMPTION.test(previous.text))
              return;

            const prop = decl.prop.toLowerCase();
            const start = rangeOf(block, decl)[0];
            const logical = logicalFor(prop);
            if (logical) {
              reportAt(context, start, decl.prop.length, "physicalProp", {
                prop,
                logical,
              });
              return;
            }
            if (
              PHYSICAL_VALUE_PROPS.has(prop) &&
              PHYSICAL_VALUE.test(decl.value.trim())
            ) {
              const value = decl.value.trim().toLowerCase();
              reportAt(
                context,
                start,
                decl.toString().length,
                "physicalValue",
                {
                  prop,
                  value,
                  logical:
                    prop === "text-align"
                      ? value === "left"
                        ? "start"
                        : "end"
                      : value === "left"
                        ? "inline-start"
                        : "inline-end",
                },
              );
              return;
            }
            if (prop.includes("-inline") && PHYSICAL_TOKEN.test(decl.value)) {
              reportAt(
                context,
                start,
                decl.toString().length,
                "physicalToken",
                {
                  prop,
                },
              );
            }
          });
        }
      },
    };
  },
};
