// @ts-check
import { posix } from "node:path";

const ROUTE_FOLDER = /^_[a-z]/;

/** @param {string} name */
export const isRouteFolder = (name) => ROUTE_FOLDER.test(name);

/**
 * The innermost route folder around `file`.
 * @param {string} file
 */
export function routeFolderOf(file) {
  const parts = posix.dirname(file).split("/");
  const last = parts.findLastIndex(isRouteFolder);
  return last < 0 ? null : parts.slice(0, last + 1).join("/");
}

/** @param {string} path */
const fromSrc = (path) =>
  path.replaceAll("\\", "/").replace(/^(?:.*\/)?src\//, "");

/** @type {import("eslint").Rule.RuleModule} */
export default {
  meta: {
    type: "problem",
    docs: {
      description:
        "Disallow importing from a route folder (a folder that starts with _) outside that folder.",
    },
    schema: [],
    messages: {
      closed:
        "`{{folder}}` is private to its route. Move the imported file to the lowest folder that holds everything using it.",
    },
  },
  create(context) {
    const file = fromSrc(context.filename);
    /** @param {import("estree").Node | null | undefined} source */
    const check = (source) => {
      if (source?.type !== "Literal" || typeof source.value !== "string") {
        return;
      }
      const path = source.value;
      if (!/^(@|\.{1,2})\//.test(path)) return;
      const target = path.startsWith("@/")
        ? path.slice(2)
        : posix.join(posix.dirname(file), path);
      const folder = routeFolderOf(target);
      if (folder && !file.startsWith(`${folder}/`)) {
        context.report({ node: source, messageId: "closed", data: { folder } });
      }
    };
    return {
      ImportDeclaration: (node) => check(node.source),
      ImportExpression: (node) => check(node.source),
      ExportNamedDeclaration: (node) => check(node.source),
      ExportAllDeclaration: (node) => check(node.source),
    };
  },
};
