import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { brokenLinks, headingIds } from "../scripts/checkDocsLinks";

describe("headingIds", () => {
  it("slugs headings the way MkDocs does", () => {
    const ids = headingIds(
      [
        "# Pouët, CSDb & more",
        "## `scan.priority.metadata`",
        "## [Notes](notes.md)",
        "## Setup",
        "## Setup",
        "## Custom {#my-id}",
        "```yaml",
        "# not a heading",
        "```",
      ].join("\n"),
    );
    expect([...ids]).toEqual([
      "pouet-csdb-more",
      "scanprioritymetadata",
      "notes",
      "setup",
      "setup_1",
      "my-id",
    ]);
  });
});

describe("brokenLinks", () => {
  let root = "";
  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), "docs-links-"));
    mkdirSync(join(root, "docs/using/saves"), { recursive: true });
    writeFileSync(join(root, "docs/using/notes.md"), "# Notes\n\n## Tags\n");
    writeFileSync(join(root, "docs/using/saves/index.md"), "# Saves\n");
  });
  afterEach(() => rmSync(root, { recursive: true }));

  it("reports only missing pages and headings", () => {
    expect(
      brokenLinks(root, {
        notes: "using/notes/",
        tags: "using/notes/#tags",
        saves: "using/saves/",
        heading: "using/notes/#gone",
        page: "using/gone/",
      }),
    ).toEqual([
      "heading: no heading for using/notes/#gone",
      "page: no page for using/gone/",
    ]);
  });
});
