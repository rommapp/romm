/**
 * Fails when a file in src is not in the folder its imports call for.
 * Usage: tsx scripts/checkFolders.ts [--json]
 */
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { basename, dirname } from "node:path/posix";
import { fileURLToPath } from "node:url";
import {
  isRouteFolder,
  routeFolderOf,
} from "../eslint-plugin-romm/rules/no-private-route-import.js";

export interface Link {
  from: string;
  to: string;
}

export interface Code {
  files: string[];
  links: Link[];
  /** Dialogs, linked from the files that emit the event opening them. */
  opens: Link[];
  pages: string[];
  layouts: string[];
}

export type Rule =
  "outside-app" | "one-route" | "private-folder" | "lowest-folder";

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
// It imports every dialog, so its links don't show who uses one.
const DIALOG_LOADER = "GlobalDialogs.vue";
const LAYOUT = /^app\/layouts\/\w+Layout\.vue$/;
const NOT_CODE =
  /\.(test|spec|stories|fixtures|plays)\.|Fixture|(^|\/)fixtures\.ts$|(^|\/)test-utils\//;

const isCode = (file: string) =>
  /\.(ts|vue|js)$/.test(file) && !NOT_CODE.test(file);

const within = (file: string, folder: string) => file.startsWith(`${folder}/`);
const inIsland = (path: string) => within(`${path}/`, "app/islands");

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

const rootsOf = ({ pages, layouts }: Code) => new Set([...pages, ...layouts]);

const usesOf = ({ links, opens }: Code) => [
  ...links.filter(({ from }) => basename(from) !== DIALOG_LOADER),
  ...opens,
];

function usersOf(code: Code, roots: Set<string>): Map<string, string[]> {
  const users = new Map<string, string[]>();
  for (const { from, to } of usesOf(code)) {
    if (from === to || roots.has(to)) continue;
    users.set(to, [...(users.get(to) ?? []), from]);
  }
  return users;
}

// Files that keep their folder or that nothing uses, so what they import must
// be open to them.
function fixedFiles(code: Code, roots: Set<string>): string[] {
  const users = usersOf(code, roots);
  return code.files.filter((file) => !canMove(file, roots) || !users.has(file));
}

function ownersOf(code: Code, roots: Set<string>): Map<string, Set<string>> {
  const uses = Map.groupBy(usesOf(code), ({ from }) => from);
  const owners = new Map<string, Set<string>>();
  for (const root of fixedFiles(code, roots)) {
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
  const roots = rootsOf(code);
  const owners = ownersOf(code, roots);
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
  const roots = rootsOf(code);
  const users = usersOf(code, roots);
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
  const roots = rootsOf(code);
  const users = usersOf(code, roots);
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

// In order of precedence: a file is reported once, by the first rule it breaks.
const RULES = [
  outsideTheSides,
  outsideTheirRoute,
  sharedButPrivate,
  aboveTheirUsers,
];

const fromRoot = (path: string) => join(import.meta.dirname, "..", path);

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
  return {
    files,
    links,
    opens: dialogOpeners(files, links),
    pages: files.filter((file) => file.endsWith(".page.vue")),
    layouts: files.filter((file) => LAYOUT.test(file)),
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const code = readCode();
  const found = RULES.flatMap((rule) => rule(code));
  const misplaced = found.filter(
    ({ file }, i) => found.findIndex((move) => move.file === file) === i,
  );
  if (process.argv.includes("--json")) {
    console.log(JSON.stringify(misplaced, null, 2));
  } else {
    for (const { rule, file, to, because } of misplaced) {
      console.error(`${rule}: move ${file} to ${to}, because ${because}.`);
    }
    if (!misplaced.length) console.log("Every file is in the right folder.");
  }
  process.exitCode = misplaced.length ? 1 : 0;
}
