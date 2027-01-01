# RomM - Repository Guide for Contributors & Agents

RomM is a self-hosted ROM manager and player: scan a game library off disk, enrich it with metadata from 10+ providers, browse it in a web UI, and play in the browser.

---

The frontend talks to the backend over `/api/*` (REST) and `/ws` (Socket.IO). TypeScript types are **generated** from the backend's OpenAPI schema into `frontend/src/__generated__/` - the backend is the single source of truth for API shapes.

## Deep-dive references

- **`.claude/skills/backend-development/`** - backend layers and conventions in `SKILL.md`, and one file per area in `references/` (runtime, database, caching, auth, library, sockets, sync, snapshots, notifications).
- **`frontend/AGENTS.md`** - frontend directories, startup and the route guard. The `frontend-*` skills hold the rules for components, theming, input, i18n and data flow.
- **`DEVELOPER_SETUP.md`** - Docker and manual local setup (mock library, `.env`, services).
- **`CONTRIBUTING.md`** - contribution flow, the vouch system, translations.
- **`AI_POLICY.md`** - **AI-assistance disclosure** and the rules for AI-written contributions.

---

## Stack-specific guidance

`frontend/AGENTS.md` (frontend layout, startup, routing and commands) and `backend/AGENTS.md` (backend commands) load when you work in those directories. The UI lives in `frontend/src/`.

---

## Skills - load the focused guide for your task

RomM's own skills live in `.claude/skills/` and carry the detailed rules. Invoke the one that matches what you're doing. `draft-announcement`, `adopt-pr` and `decline-vouch` are run by the user, not auto-invoked.

The generic skills (security audit, the PR gauntlet, review-bot triage, prose, design, planning) come from the `rommapp-skills` marketplace in [rommapp/agent-skills](https://github.com/rommapp/agent-skills), which `.claude/settings.json` registers. Trusting the folder doesn't install its plugins, so run this once per checkout:

```bash
for p in review writing design planning; do claude plugin install "$p@rommapp-skills" --scope project; done
```

They are namespaced: `/review:pr-ready` and `/review:address-bot-reviews` are run by the user, and `review:security-audit`, `writing:humanizer` and the rest load on their own. `review-polish` here is an overlay on `review:code-polish`: it holds RomM's commands and cases, and wins where the two disagree. When an org skill runs agents in parallel, give each its own `ROMM_TEST_DB_TAG`.

---

## Repo-wide rules

**Disclose AI assistance in the PR.** RomM requires it (see `AI_POLICY.md`): state that AI was used and to what extent. This is mandatory and non-negotiable for agent-written contributions.
**Branch off `master`; open PRs against `master`.** Fork → feature branch → PR. Don't push to `master`.
**Linting is via [Trunk](https://trunk.io)** (`trunk fmt && trunk check`), which wraps ruff, black, isort, ESLint, Prettier, and more, and runs in CI on every PR. **Never commit with `--no-verify`.**
**The backend owns the API contract.** Changed a response schema or route? Regenerate frontend types (`npm run generate:branch`) and re-typecheck.
**Tests travel with code.** New logic gets a test; new endpoints get endpoint tests; new v2 primitives get a Storybook story (+ `play()` if interactive).
**Verify before handoff.** Don't say "done" on UI work without testing it in the browser in both themes and all input modalities. See `review-polish`.
**English first.** Outside of language files, all code, comments, identifiers, `.md` files, and commit/PR messages are in English.
**No em-dashes.** Never use em-dashes (U+2014) when writing comments or text. Use commas, parentheses, or separate sentences instead. An em-dash string literal is code (an empty-value glyph) and stays allowed.
**Prefer a check to a model review.** A mechanical rule (an import, a character, a CSS pattern, an SFC shape) belongs in ESLint, `tsconfig`, or Trunk. When a review finding repeats, propose a check as a named follow-up; see `review-polish`.
**Keep comments short.** Comments should be concise, and focus on the "why" rather than the "what" (the code itself is the "what"). A comment is one or two lines; a docstring is one sentence plus `Args:`/`Returns:` when the signature needs it. Three or more lines of prose means you are explaining, not commenting. See `review-polish` for what to cut.
**Don't restate the code.** The code is self-documenting, so skip comments that narrate what a reader can already see (which button sits where, that something is disabled when empty, obvious ordering). Comment only non-obvious "why" that the code can't convey on its own.
**One home per value.** Before declaring a constant, type, limit, regex, or store getter, search for an existing one and import it. Validation limits live on the model and are imported by endpoints; a type lives in the component that owns it and is exported. Don't add a near-duplicate that differs only by sorting, and don't invent an identity scheme where a foreign key already exists.
**ROM and platform visibility is access control.** A ROM or platform hidden from a user, directly or by age limit, must be unreachable for them, not only absent from lists. Any route, task or socket event that reaches a ROM-, platform- or firmware-linked resource checks visibility: `visible_rom_or_404`/`visible_platform_or_404`/`visible_firmware_or_404` on a single fetch (one 404 for missing and hidden), a `visibility` filter in SQL (before any limit) on a list, and the ROM's audience on a broadcast. Handler queries take `visibility` as a required argument, and a system caller passes `UNRESTRICTED` explicitly. A hidden resource answers like a missing one. Files under `/assets/romm/resources/` are served by nginx without auth and are out of scope.
**Fix the query before you cache it.** Searching bypasses the gallery cache, and editing and scanning clear it, so the uncached request has to be fast enough by itself. Report timings uncached. Before adding or widening a cache, read `.claude/skills/backend-development/references/caching.md`.
**Pin what you fetch and run.** `npx`, `pnpm dlx`, `yarn dlx`, `bunx`, `uvx` and `pipx run` take an exact version (`pkg@1.2.3`, `pkg==1.2.3`), and a download is never piped into a shell. `.claude/hooks/guard_remote_exec.py` blocks agent commands that break this.
**Never commit secrets.** Never commit secrets (API keys, passwords, tokens, etc.) to the repo. Use environment variables or secret management tools instead.
**Commit Coherence journal files that record something.** Commit a new `.coherence/journal/*.jsonl` file with the code it describes when it holds a real decision, defect or escalation. Leave it out of the commit when it only holds skipped practice steps.
**Don't explain a change.** Avoid comments that explain why a change was made to the code, or that record what the code used to do. Focus instead on the current behaviour of the code and how it works. Reasons for a change go in the commit message and the PR body.
**Keep named paths current.** `python3 .github/scripts/check_paths.py` fails when a doc or config names a repo path that doesn't exist, and CI runs it on every PR. Run it after moving or deleting files.
**Python tools live in `backend/tools/`.** Standalone dev/test utilities and scripts (not part of the app runtime) go in `backend/tools/`, not scattered across `backend/`.
**Link PRs to issues.** In the PR description, use `Fixes #XXXX` for issue/bug fixes and `Closes #XXXX` for feature implementations.
**Use the PR template.** Base every PR description on `.github/PULL_REQUEST_TEMPLATE.md`.
**Document user-facing features.** A new page, setting or behaviour that users will have questions about ships with a PR to [rommapp/docs](https://github.com/rommapp/docs), and its UI links to that page with a (?) icon. Merge the docs PR first, since CI checks each link against the docs repo's `main`. See "Docs links" in the `frontend-components` skill.
**Show UI changes in the PR.** A PR that touches anything visible ships with at least one screenshot under the template's `Screenshots` heading, captured from the running app during the `review-polish` browser pass. Enough shots to convey what changed, not a catalogue of every state. Save the files outside the repo and never commit them, and upload them with `gh pr create --attach` (or `gh pr edit --attach` on an existing PR) rather than handing the paths to the user. `--attach` needs gh 2.99.0 or later (check `gh --version`). Claude Code cloud sessions block the GraphQL API that `gh pr create` and `gh pr edit` use, so there `--attach` fails whatever the version: send the files to the user to attach instead.
**Diagram architectural changes in the PR.** When a change moves a boundary (a new service, task, or provider in a path, a model relationship, a different call path across layers, an auth or socket flow), the PR description carries a `mermaid` block showing it. GitHub renders them. Draw what changed, not the whole system. See `review-polish`.

---

## Never run the full backend test suite locally

A bare `uv run pytest` (or `pytest -vv`) over `backend/` runs serially, takes 20+ minutes, and
burns a huge number of tokens on output. Don't do it, even to "double check" at the end.

Instead, select the tests affected by the change and run only those. Add `-n auto` when the
selection spans a directory or more: the suite is set up for `pytest-xdist` (one database per
worker).

```bash
cd backend
uv run pytest tests/path/to/test_file.py                # one file
uv run pytest tests/path/to/test_file.py::test_name     # one test
uv run pytest -n auto tests/handler/ tests/endpoints/   # affected areas, in parallel
uv run pytest -k "scan or queue"                        # by name pattern
```

It gains nothing on a single file or test, and `--pdb` and `-s` don't work under it, so drop it
when debugging.

Pick the targets from the diff: the test file mirroring each changed module
(`backend/<area>/x.py` → `backend/tests/<area>/test_x.py`), plus the tests of the
callers of anything whose signature or behavior you changed (`grep` for the symbol).

CI runs the whole suite on the PR, against MariaDB, MySQL and PostgreSQL (`pytest.yml`).
That is the place for full-suite coverage; local runs stay scoped.

**In a git worktree, run tests against a temporary database.** Every checkout shares
`romm_test`, and one on another branch can migrate it to a revision yours lacks, so
every test errors in setup with `Can't locate revision`. In a linked worktree,
`backend/conftest.py` sets `ROMM_TEST_DB_TAG` to the worktree's folder name plus a
short hash of its path: the run creates and migrates `romm_test_tmp_<tag>` (one per
xdist worker), then drops it at the end. Set the variable yourself to pick another tag,
for example to run two suites in one worktree at once. Never `stamp` or downgrade the
shared `romm_test`.

---

## Environment setup

Each tool version is pinned in one file: Python in `.python-version`, uv as `ARG UV_VERSION` in `docker/Dockerfile`, and Node in `frontend/.nvmrc`. Don't install these by hand. Run `scripts/dev-setup.sh`, which installs the pinned toolchain, the backend and frontend dependencies, and the Trunk launcher, and skips anything already in place. Add `--db` to also install and start PostgreSQL with the pytest database (`--mariadb` for MariaDB) (Debian/Ubuntu only). Rerun it whenever a version is wrong or a dependency is missing.

In Claude Code cloud sessions, `.claude/hooks/cloud-setup.sh` runs `scripts/dev-setup.sh --db` at session start. Setting the environment's setup script to `bash /home/user/romm/scripts/dev-setup.sh --db || true` gets the install cached in the environment snapshot, so the hook only has to restart PostgreSQL. The setup script doesn't run from the repo root and `CLAUDE_PROJECT_DIR` isn't set yet, so the path must be absolute. The cloud clone lives at `/home/user/<repo-name>`; adjust the path for a renamed fork. `|| true` keeps a failed install from blocking the session (the hook retries it). Other agents should run `scripts/dev-setup.sh --db` from the repo root as their setup step.

To run Claude Code's Bash commands in a sandbox, copy `.claude/sandbox.example.json` into the gitignored `.claude/settings.local.json`: writes stay in the checkout and the tool caches, network access is limited to GitHub, npm, PyPI and Trunk, and SSH and cloud credentials are hidden. It's opt-in because Trunk can't lint inside it (the sandbox blocks the `setpriority()` call its daemon makes for each linter), so `trunk check` and the pre-commit hook have to run outside Claude. `scripts/dev-setup.sh` installs the toolchain into `~/.local`, which the sandbox can't write, so run it in your own terminal too. On Linux the sandbox needs `bubblewrap` and `socat`. Add machine-specific paths to the same file, for example an SSH agent socket under `sandbox.network.allowUnixSockets`, or the main checkout's `frontend/node_modules` under `sandbox.filesystem.allowWrite` when a worktree symlinks it.

---

## Quick command reference

**Setup:** see `DEVELOPER_SETUP.md`. Docker path is `cp env.template .env` → `docker compose build` → `docker compose up -d` (app at `http://localhost:3000`).

**Lint (both stacks):** `trunk fmt && trunk check`.
