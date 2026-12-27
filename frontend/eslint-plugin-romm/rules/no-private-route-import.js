// @ts-check
import { posix } from "node:path";

export const ROUTE_FOLDER = /^_[a-z]/;

/** @param {string} path */
const fromSrc = (path) =>
  path.replaceAll("\\", "/").replace(/^(?:.*\/)?src\//, "");

/**
 * The innermost route folder around `target` that `file` is not in.
 * @param {string} file
 * @param {string} target
 */
function closedFolder(file, target) {
  const parts = posix.dirname(target).split("/");
  const last = parts.findLastIndex((part) => ROUTE_FOLDER.test(part));
  if (last < 0) return null;
  const folder = parts.slice(0, last + 1).join("/");
  return file.startsWith(`${folder}/`) ? null : folder;
}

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
        "`{{folder}}` is private to its route. Move this file to the lowest folder that holds everything using it.",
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
      const folder = closedFolder(file, target);
      if (folder) {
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
