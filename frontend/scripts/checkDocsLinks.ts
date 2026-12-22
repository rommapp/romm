/**
 * checkDocsLinks: fails when a target in src/utils/docsLinks.ts has no page or
 * heading in a checkout of rommapp/docs.
 *
 * Usage: tsx scripts/checkDocsLinks.ts <docs checkout>
 */
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { DOCS_PATHS } from "../src/utils/docsLinks";

/** The heading ids MkDocs generates, following Python-Markdown's `toc`. */
export function headingIds(markdown: string): Set<string> {
  const ids = new Set<string>();
  let fence: string | null = null;
  for (const line of markdown.split("\n")) {
    const marker = /^\s*(`{3,}|~{3,})/.exec(line)?.[1];
    if (marker) {
      if (!fence) fence = marker;
      else if (marker.startsWith(fence)) fence = null;
      continue;
    }
    const heading = fence ? null : /^#{1,6}\s+(.+?)\s*#*$/.exec(line)?.[1];
    if (!heading) continue;

    const explicit = /\{[^}]*#([\w-]+)[^}]*\}$/.exec(heading)?.[1];
    if (explicit) {
      ids.add(explicit);
      continue;
    }
    const slug = heading
      .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/<[^>]+>/g, "")
      .normalize("NFKD")
      .replace(/[^\w\s-]/g, "")
      .trim()
      .toLowerCase()
      .replace(/[-\s]+/g, "-");
    let id = slug;
    for (let n = 1; ids.has(id); n++) id = `${slug}_${n}`;
    ids.add(id);
  }
  return ids;
}

/** One message per target that the docs checkout doesn't have. */
export function brokenLinks(
  docsRoot: string,
  paths: Record<string, string> = DOCS_PATHS,
): string[] {
  const broken: string[] = [];
  for (const [topic, target] of Object.entries(paths)) {
    const [page = "", anchor] = target.split("#");
    const base = join(docsRoot, "docs", page);
    const file = [`${base.replace(/\/$/, "")}.md`, join(base, "index.md")].find(
      (candidate) => existsSync(candidate),
    );
    if (!file) broken.push(`${topic}: no page for ${target}`);
    else if (anchor && !headingIds(readFileSync(file, "utf8")).has(anchor)) {
      broken.push(`${topic}: no heading for ${target}`);
    }
  }
  return broken;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const docsRoot = process.argv[2];
  if (!docsRoot) {
    console.error("Usage: tsx scripts/checkDocsLinks.ts <docs checkout>");
    process.exit(2);
  }
  const broken = brokenLinks(docsRoot);
  for (const message of broken) console.error(message);
  if (broken.length > 0) process.exit(1);
  console.log(`All ${Object.keys(DOCS_PATHS).length} docs links resolve.`);
}
