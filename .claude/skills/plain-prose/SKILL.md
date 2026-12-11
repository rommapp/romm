---
name: plain-prose
description: RomM's overlay on writing:plain-prose. Adds where reader-facing prose lives in RomM (route and schema docstrings, description= on Query, PathVar, Path, Header, Form and Field, HTTPException details, en_US locale strings), RomM's API phrasing and the responses= rule for route errors, backend/tools/prose_check.py to extract the prose, and the Trunk prose-check for the rules a regex can decide. Use before opening a PR, when reviewing reader-facing text, or when asked to clean up wording across an area.
---

# Plain prose: RomM overlay

Apply `writing:plain-prose` first. Its rules ("What to fix") and its phrasing
table hold here as written. This file adds where prose lives in RomM, RomM's
API phrasing, and the tooling, and wins where the two disagree.

## Where prose lives in RomM

| Surface                                                                                                            | Sentence or label?                                                                                                                                                                                                                                                                             |
| ------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Route docstrings, schema field docstrings, `description=` on `Query`, `PathVar`, `Path`, `Header`, `Form`, `Field` | Sentences. They are the public API docs.                                                                                                                                                                                                                                                       |
| `HTTPException(detail=...)`, raised error messages, log messages                                                   | Sentences.                                                                                                                                                                                                                                                                                     |
| Docstrings and comments                                                                                            | Sentences, kept to one or two lines (`AGENTS.md`). Fix clipping with whole words, then cut content if it no longer fits.                                                                                                                                                                       |
| `frontend/src/locales/en_US/*.json`                                                                                | Labels are fragments by design: buttons, titles, menu items, column headers, chips ("Add labels", "Achievements"). Text that ends in a period, and keys ending in `-desc`, `-hint`, `-help`, `-tooltip`, `-empty`, `-subtitle`, `-error`, `-warning`, `-confirm` or `-message`, are sentences. |

Leave alone: identifiers and code in backticks, lint and type directives,
commented-out code, provider text quoted verbatim, test fixtures, other locales
(`en_US` is the source; see `frontend-i18n`), and `__generated__` files, which
you regenerate instead.

## RomM's API phrasing

Two rows join the org skill's phrasing table:

| Idea              | Phrasing                                |
| ----------------- | --------------------------------------- |
| A route error     | See below.                              |
| A parameter error | An unknown or expired code returns 404. |

A route's error statuses go in `responses=` on its decorator, not in its
docstring. FastAPI lists them in the Responses table, and the schema carries
them as data:

```python
@protected_route(
    router.get,
    "/pkgj/psvita/games",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The library has no PlayStation Vita platform."
        }
    },
)
def pkgj_psv_games_feed(request: Request) -> Response:
    """Get the PKGj feed of PlayStation Vita games as tab-separated text."""
```

Give each entry a `description`, since an empty `{}` shows only "Not Found".
Keep an error in a parameter's description when that parameter causes it, as
in the table. A hidden rom, platform or firmware answers like a missing one,
so describe the 404 as "No rom the caller can see matches", never as "the rom
is hidden".

Route and schema docstrings take no `Args:`, `Returns:` or `Raises:` blocks.
FastAPI and Pydantic publish the docstring verbatim, so those sections reach
the API docs as plain text.

## How to run it in RomM

**1. Mechanical rules.** `trunk check` runs `prose-check` (defined in
`.trunk/trunk.yaml`) on changed files and reports only new issues. Fix what it
flags first.

**2. Extract the prose.** One JSON line per prose unit, with its path, line,
kind (`comment`, `docstring`, `description`, `detail`, `error`, `log`,
`locale:<key>`...) and text. A directory expands to the source files under it:

```bash
python3 backend/tools/prose_check.py extract --diff origin/master... > /tmp/prose.jsonl
python3 backend/tools/prose_check.py extract backend/endpoints/roms/   # an area, whole files
```

`--diff` keeps only the units that overlap lines added since the base. Give it
paths too, before or after the option, to limit the diff to them.

**3. Review.** Read every unit against "What to fix" in `writing:plain-prose`.
Up to about 150 units, do it yourself. Beyond that, split the JSONL into batches
of about 100 by file, and give each batch to a subagent with both skills' rules
and the instruction to return only the units that need a change, as `path`,
`line`, the old text and the new text. A subagent proposes; you apply and check, because it cannot see
the other batches and drifts from the phrasing table.

**4. Apply.** Edit the source, never the extract. Then:

- API text: regenerate the frontend types. With no server running, dump the
  schema with `backend/tools/dump_openapi.py` and feed it to the `openapi`
  command from the `generate` script in `frontend/package.json`. The generated
  diff must be comment-only.
- `en_US` text: follow `frontend-i18n`.
- `trunk fmt && trunk check`, and `backend/tests/endpoints/test_openapi_docs.py`
  when API text changed.

**5. Run `writing:humanizer`** over the same prose, within the scope below.

For a codebase-wide pass, go one area at a time (a router, a component folder,
a locale file), one PR each, so a reviewer can read the rewrites.

## Humanizer scope in RomM

`writing:humanizer` runs after this pass. In file mode it edits the Markdown
paragraphs a change touches, and comments and docstrings on added lines. Skip
locale files, paths in the `.trunk/trunk.yaml` `ignore` list, test fixtures,
response schema docstrings (they're API contract text), and lint or type
directives (`# noqa`, `# type: ignore`, `eslint-disable`), whose dash separators
are syntax. Rewritten text still meets the comment rules in `AGENTS.md`, and a
file's existing headings and bold labels stay. Then run
`trunk fmt && trunk check` on the files it touched.

## Adding a rule to `prose_check`

Keep the script stdlib only: Trunk runs it on the Python runtime pinned in
`.trunk/trunk.yaml`, with no project dependencies installed.

A regex rule fails CI, so it has to be right almost every time. Before adding
one, run it over the whole codebase (`python3 backend/tools/prose_check.py
check $(git ls-files 'backend/*.py' 'frontend/src/*.ts' 'frontend/src/*.vue')`)
and read every hit. Add it only if nearly all of them are real, with a passing
and a failing case in `backend/tests/tools/test_prose_check.py`. Everything
else belongs in "What to fix" above.
