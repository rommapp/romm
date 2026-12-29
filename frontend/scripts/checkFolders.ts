/**
 * Fails when a file in src is not in the folder its imports and routes call for.
 * Usage: tsx scripts/checkFolders.ts [--json]
 */
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { basename, dirname } from "node:path/posix";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { ROUTE_FOLDER } from "../eslint-plugin-romm/rules/no-private-route-import.js";

export interface Link {
  from: string;
  to: string;
}

export interface Page {
  file: string;
  folder: string;
}

export interface Code {
  files: string[];
  links: Link[];
  opens: Link[];
  pages: Page[];
  layouts: string[];
}

export type Rule =
  | "outside-app"
  | "page-folder"
  | "one-route"
  | "private-folder"
  | "lowest-folder";

export interface Misplaced {
  rule: Rule;
  file: string;
  to: string;
  because: string;
}

interface CruisedModule {
  source: string;
  dependencies: { resolved: string }[];
}

const SIDES = new Set(["app", "lib", "locales", "__generated__", "main.ts"]);
const DRAWERS = new Set([
  "components",
  "composables",
  "layouts",
  "plugins",
  "router",
  "services",
  "stores",
  "types",
  "utils",
  "views",
]);
const KINDS_OF_COMPONENT = new Set(["shared", "Dialogs"]);
const DIALOG_LOADER = "GlobalDialogs.vue";
const NOT_CODE =
  /\.(test|spec|stories|fixtures|plays)\.|Fixture|(^|\/)fixtures\.ts$|(^|\/)test-utils\//;

export const isCode = (file: string) =>
  /\.(ts|vue|js)$/.test(file) && !NOT_CODE.test(file);

const isRouteFolder = (name: string) => ROUTE_FOLDER.test(name);
const within = (file: string, folder: string) => file.startsWith(`${folder}/`);
const inIsland = (path: string) => within(`${path}/`, "app/islands");
const kebab = (name: string) =>
  name.replace(/([a-z0-9])([A-Z])/g, "$1-$2").toLowerCase();

function common(folders: string[]): string {
  const [first = "", ...rest] = folders;
  return rest
    .reduce((shared, folder) => {
      const parts = folder.split("/");
      const end = shared.findIndex((part, i) => part !== parts[i]);
      return end < 0 ? shared : shared.slice(0, end);
    }, first.split("/"))
    .join("/");
}

export function routeFolderOf(file: string): string | null {
  const parts = dirname(file).split("/");
  const last = parts.findLastIndex(isRouteFolder);
  return last < 0 ? null : parts.slice(0, last + 1).join("/");
}

const routeNamesOf = (path: string) =>
  path.split("/").filter(isRouteFolder).join("/");

function insideItsFolder(file: string, home: string, feature = false): string {
  const parts = file.split("/").slice(1);
  const drawer = DRAWERS.has(parts[0] ?? "") ? parts.shift() : undefined;
  const [group = ""] = parts;
  if (
    (drawer === "components" || drawer === "views") &&
    parts.length > 1 &&
    (!feature || KINDS_OF_COMPONENT.has(group))
  ) {
    parts.shift();
  }
  const rest = parts.filter((part) => !isRouteFolder(part));
  if (rest.length > 1 && rest[0] === basename(home)) rest.shift();
  return rest.join("/");
}

function isShared(folder: string): boolean {
  const [side, first, ...rest] = folder.split("/");
  if (side !== "app" || !first) return true;
  if (!DRAWERS.has(first) || first === "layouts") return false;
  const [group] = rest;
  return first !== "components" || !group || KINDS_OF_COMPONENT.has(group);
}

export function outsideTheSides({ files }: Code): Misplaced[] {
  return files
    .filter((file) => !SIDES.has(file.split("/")[0] ?? ""))
    .map((file) => ({
      rule: "outside-app" as const,
      file,
      to: `app/${file}`,
      because: "code in src goes in app or lib",
    }));
}

export function misplacedPages({ pages }: Code): Misplaced[] {
  return pages
    .filter(({ file }) => !inIsland(file))
    .filter(
      ({ file, folder }) =>
        routeNamesOf(dirname(file)) !== routeNamesOf(folder),
    )
    .map(({ file, folder }) => ({
      rule: "page-folder" as const,
      file,
      to: `${folder}/${basename(file)}`,
      because: `it is the page for ${folder}`,
    }));
}

interface Usage {
  roots: Set<string>;
  users: Map<string, string[]>;
}

function usersOf({ links, opens, files, pages, layouts }: Code): Usage {
  const roots = new Set([...pages.map(({ file }) => file), ...layouts]);
  const known = new Set(files);
  const users = new Map<string, string[]>();
  for (const { from, to } of [
    ...links.filter((link) => basename(link.from) !== DIALOG_LOADER),
    ...opens,
  ]) {
    if (from === to || roots.has(to)) continue;
    if (!known.has(from) || !known.has(to)) continue;
    users.set(to, [...(users.get(to) ?? []), from]);
  }
  return { roots, users };
}

/** Files that keep their folder or that nothing uses, so what they import must be open to them. */
function fixedFiles({ files }: Code, { roots, users }: Usage): string[] {
  return files.filter((file) => !canMove(file, roots) || !users.has(file));
}

function ownersOf(code: Code, usage: Usage): Map<string, Set<string>> {
  const { roots } = usage;
  const uses = Map.groupBy(
    [
      ...code.links.filter(({ from }) => basename(from) !== DIALOG_LOADER),
      ...code.opens,
    ],
    ({ from }) => from,
  );
  const owners = new Map<string, Set<string>>();
  for (const root of fixedFiles(code, usage)) {
    const folder = inIsland(root)
      ? root.split("/").slice(0, 3).join("/")
      : (routeFolderOf(root) ?? dirname(root));
    const seen = new Set([root]);
    const queue = [root];
    for (let file = queue.pop(); file; file = queue.pop()) {
      for (const { to } of uses.get(file) ?? []) {
        if (seen.has(to) || roots.has(to)) continue;
        seen.add(to);
        queue.push(to);
        owners.set(to, (owners.get(to) ?? new Set()).add(folder));
      }
    }
  }
  return owners;
}

const canMove = (file: string, roots: Set<string>) =>
  within(file, "app") &&
  !file.endsWith(".d.ts") &&
  !inIsland(file) &&
  !roots.has(file);

export function outsideTheirRoute(code: Code): Misplaced[] {
  const usage = usersOf(code);
  const { roots } = usage;
  const owners = ownersOf(code, usage);
  return code.files.flatMap((file) => {
    const folders = [...(owners.get(file) ?? [])].sort();
    if (!folders.length || !canMove(file, roots)) return [];
    const home = common(folders);
    if (isShared(home) || inIsland(home) || within(file, home)) return [];
    return {
      rule: "one-route" as const,
      file,
      to: `${home}/${insideItsFolder(file, home)}`,
      because: `only ${folders.join(" and ")} can reach it`,
    };
  });
}

export function aboveTheirUsers(code: Code): Misplaced[] {
  const { roots, users } = usersOf(code);
  return code.files.flatMap((file) => {
    const folders = [...new Set((users.get(file) ?? []).map(dirname))].sort();
    if (!folders.length || !canMove(file, roots)) return [];
    if (routeFolderOf(file)) return [];
    const home = common(folders);
    if (isShared(home) || inIsland(home)) return [];
    if (within(file, home) || within(`${home}/`, dirname(file))) return [];
    return {
      rule: "lowest-folder" as const,
      file,
      to: `${home}/${insideItsFolder(file, home, true)}`,
      because: `everything that uses it is in ${home}`,
    };
  });
}

function sharedFolderFor(path: string): string {
  if (path.endsWith(".vue")) return "app/components/shared";
  if (/^use[A-Z]/.test(path)) return "app/composables";
  return path.startsWith("api/") ? "app/services" : "app/utils";
}

export function sharedButPrivate(code: Code): Misplaced[] {
  const { roots, users } = usersOf(code);
  return code.files.flatMap((file) => {
    const folder = routeFolderOf(file);
    if (!folder || !canMove(file, roots)) return [];
    const usedBy = users.get(file) ?? [];
    const outside = usedBy.filter((user) => !within(user, folder)).sort();
    if (!outside.length) return [];
    const shared = common([...new Set(usedBy.map(dirname))].sort());
    const inside = insideItsFolder(file, shared);
    const home =
      isShared(shared) || inIsland(shared) ? sharedFolderFor(inside) : shared;
    return {
      rule: "private-folder" as const,
      file,
      to: `${home}/${inside}`,
      because: `${outside.join(" and ")} can't import from ${folder}`,
    };
  });
}

export const RULES: Record<Rule, (code: Code) => Misplaced[]> = {
  "outside-app": outsideTheSides,
  "page-folder": misplacedPages,
  "one-route": outsideTheirRoute,
  "private-folder": sharedButPrivate,
  "lowest-folder": aboveTheirUsers,
};

export const CHECKED: Rule[] = [
  "outside-app",
  "page-folder",
  "one-route",
  "private-folder",
  "lowest-folder",
];

export function renamed(code: Code, moves: Map<string, string>): Code {
  const now = (file: string) => moves.get(file) ?? file;
  const links = (list: Link[]) =>
    list.map(({ from, to }) => ({ from: now(from), to: now(to) }));
  return {
    files: code.files.map(now).sort(),
    links: links(code.links),
    opens: links(code.opens),
    pages: code.pages.map(({ file, folder }) => ({ file: now(file), folder })),
    layouts: code.layouts.map(now),
  };
}

const fromRoot = (path: string) => join(import.meta.dirname, "..", path);

function parse(path: string): ts.SourceFile {
  const text = readFileSync(fromRoot(`src/${path}`), "utf8");
  return ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true);
}

function importedBy(node: ts.Node): string | null {
  let found: string | null = null;
  const visit = (child: ts.Node) => {
    const [target] = ts.isCallExpression(child) ? child.arguments : [];
    if (
      ts.isCallExpression(child) &&
      child.expression.kind === ts.SyntaxKind.ImportKeyword &&
      target &&
      ts.isStringLiteral(target)
    ) {
      found = target.text.replace(/^@\//, "");
    }
    ts.forEachChild(child, visit);
  };
  visit(node);
  return found;
}

function lazyViews(file: ts.SourceFile, variable: string): Map<string, string> {
  const views = new Map<string, string>();
  const visit = (node: ts.Node) => {
    if (
      ts.isVariableDeclaration(node) &&
      node.name.getText() === variable &&
      node.initializer
    ) {
      if (ts.isObjectLiteralExpression(node.initializer)) {
        for (const entry of node.initializer.properties) {
          const view = importedBy(entry);
          if (view && entry.name) {
            views.set(entry.name.getText().replace(/[[\]]/g, ""), view);
          }
        }
      } else {
        const view = importedBy(node.initializer);
        if (view) views.set(variable, view);
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return views;
}

function pagesOf(routerFile: string, routesFile: string) {
  const router = parse(routerFile);
  const routes = parse(routesFile);
  const views = lazyViews(routes, "routeComponents");
  const missing = lazyViews(routes, "notFoundComponent");
  const folders = new Map<string, string[]>();
  const visitRoutes = (list: ts.ArrayLiteralExpression, above: string[]) => {
    for (const route of list.elements) {
      if (!ts.isObjectLiteralExpression(route)) continue;
      const props = new Map(
        route.properties
          .filter(ts.isPropertyAssignment)
          .map((prop) => [prop.name.getText(), prop.initializer]),
      );
      const path = props.get("path");
      const segments = [
        ...above,
        ...(path && ts.isStringLiteral(path) ? path.text.split("/") : []),
      ].filter((part) => part && !part.startsWith(":"));
      const component = props.get("component");
      const name = component
        ? /routeComponent\((ROUTES\.\w+)\)/.exec(component.getText())?.[1]
        : undefined;
      const view =
        (name && views.get(name)) ??
        (component?.getText() === "notFoundComponent"
          ? missing.get("notFoundComponent")
          : component && importedBy(component));
      const children = props.get("children");
      if (view) {
        const own = segments.length
          ? segments
          : [kebab(basename(view, ".vue"))];
        const folder = ["app", ...own.map((part) => `_${part}`)].join("/");
        folders.set(view, [...(folders.get(view) ?? []), folder]);
      }
      if (children && ts.isArrayLiteralExpression(children)) {
        visitRoutes(children, segments);
      }
    }
  };
  const visit = (node: ts.Node) => {
    if (
      ts.isVariableDeclaration(node) &&
      node.name.getText() === "routes" &&
      node.initializer &&
      ts.isArrayLiteralExpression(node.initializer)
    ) {
      visitRoutes(node.initializer, []);
    }
    ts.forEachChild(node, visit);
  };
  visit(router);
  return {
    pages: [...folders]
      .map(([file, list]) => ({ file, folder: common(list) }))
      .sort((a, b) => (a.file < b.file ? -1 : 1)),
    layouts: [...lazyViews(routes, "routeLayouts").values()].sort(),
  };
}

function dialogOpeners(files: string[], links: Link[]): Link[] {
  const text = new Map(
    files.map((file) => [file, readFileSync(fromRoot(`src/${file}`), "utf8")]),
  );
  const named = (file: string, pattern: RegExp) =>
    [...(text.get(file) ?? "").matchAll(pattern)].flatMap(([, name]) =>
      name ? [name] : [],
    );
  const senders = new Map<string, string[]>();
  for (const file of files) {
    for (const name of named(file, /emitter\s*\??\.emit\(\s*["'](\w+)["']/gi)) {
      senders.set(name, [...(senders.get(name) ?? []), file]);
    }
  }
  return links
    .filter(({ from }) => basename(from) === DIALOG_LOADER)
    .flatMap(({ to }) =>
      named(to, /useEmitterEvent(?:<[^(]*>)?\(\s*["'](\w+)["']/g).flatMap(
        (name) => (senders.get(name) ?? []).map((from) => ({ from, to })),
      ),
    );
}

export function readCode(): Code {
  const bin = "node_modules/dependency-cruiser/bin/dependency-cruiser.mjs";
  const args = [
    fromRoot(bin),
    "src",
    "--config",
    ".dependency-cruiser.js",
    "-T",
    "json",
  ];
  const out = execFileSync(process.execPath, args, {
    cwd: fromRoot("."),
    encoding: "utf8",
    maxBuffer: 1 << 28,
  });
  const { modules } = JSON.parse(out) as { modules: CruisedModule[] };
  const inSrc = (path: string) => path.replace(/^src\//, "");
  const files = modules
    .map(({ source }) => inSrc(source))
    .filter((file) => isCode(file))
    .sort();
  const known = new Set(files);
  const links = modules
    .flatMap(({ source, dependencies }) =>
      dependencies.map(({ resolved }) => ({
        from: inSrc(source),
        to: inSrc(resolved),
      })),
    )
    .filter(({ from, to }) => from !== to && known.has(from) && known.has(to))
    .sort((a, b) => (a.from + a.to < b.from + b.to ? -1 : 1));
  const find = (end: string) => {
    const file = files.find((path) => path.endsWith(end));
    if (!file) throw new Error(`No ${end} in src`);
    return file;
  };
  return {
    files,
    links,
    opens: dialogOpeners(files, links),
    ...pagesOf(find("plugins/router.ts"), find("router/routes.ts")),
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const code = readCode();
  const found = CHECKED.flatMap((rule) => RULES[rule](code));
  const misplaced = found.filter(
    ({ file }, i) => found.findIndex((move) => move.file === file) === i,
  );
  if (process.argv.includes("--json")) {
    console.log(JSON.stringify(misplaced, null, 2));
  } else {
    for (const { rule, file, to, because } of misplaced) {
      console.error(`${rule}: move ${file} to ${to}, because ${because}.`);
    }
    if (!misplaced.length) console.log("Every file is in its folder.");
  }
  process.exitCode = misplaced.length ? 1 : 0;
}
