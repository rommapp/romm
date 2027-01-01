---
name: review-polish
description: "RomM's overlay on review:code-polish, the before-review and before-handoff pass. Adds RomM's recurring polish cases (limits owned by models, exported SFC types, Vue test mocks, mypy on tests), its custom ESLint plugin and Trunk regex checks, and the verification gate for both stacks: frontend (typecheck/lint/test/build/i18n/tokens), backend (pytest/alembic/mypy/trunk), the OpenAPI regen step, and the v2 browser pass in both themes and all four input modalities, plus Storybook. Use after the code works, right before committing, opening a PR, or telling the user a change is done."
---

# RomM: review polish and verification

Apply `review:code-polish` first. Its sections A to D (comments and docstrings,
one home per value, names, typed tests) and F (screenshots and a mermaid
diagram in the PR) hold here as written. This file adds RomM's recurring cases
and its verification gate, and wins where the two disagree. The cases come from
the corrections a maintainer pushed on top of 37 approved contributor PRs, so
applying them up front saves a round trip.

Polish comes first, since it renames things, extracts helpers and edits tests.
`trunk fmt && trunk check` comes last of all, so nothing lands unformatted. If
polish changed behaviour rather than only shape, rerun the tests too.

---

## RomM's recurring cases

**Comments.** `AGENTS.md` already says keep comments short, don't restate the
code, don't explain a change. Contributions still ship multi-paragraph
rationale, and it gets cut. Recent cuts: "gating it on the
ENABLE_SCHEDULED_\* flags left those jobs queued" (change history), "these are
the identifiers a user already knows a platform by" (defending the obvious),
"before RomM cleared unfetched media paths" (the product as the actor).

**One home per value:**

- Limits live on the model and endpoints import them. A
  `PLAYLIST_NAME_MAX_LENGTH = 400` in `endpoints/` that duplicates the column
  width is wrong: export it from `models/` and import it.
- A type declared in the SFC that owns it gets exported, not re-declared in a
  second SFC.
- The article list behind both the sort key and LaunchBox's inverted-title
  regex is a single `ARTICLES` tuple that both regexes are built from.
- A store getter that differs from an existing one only by sorting usually means
  the original sorts on `name` where the UI shows `display_name`. Fix the
  original.

**Tests.** mypy covers `backend/tests/`, and `vue-tsc` covers frontend tests.

- Vue component mocks use the object `props` form, since ESLint's Vue rules
  reject the array shorthand: `props: { label: { type: String, default: "" } }`.
- Build fixtures with a typed factory such as
  `function rom(overrides: Partial<DetailedRom> = {}): DetailedRom`.
- Test through the path production uses. If the endpoint moved to
  `get_roms_scalar(smart_collection_id=...)`, the test calls that, not the
  internal handler the endpoint no longer touches.

**Encode what you fixed twice.** For the frontend, a recurring pattern becomes a
stock rule in `eslint.config.js`, or
`frontend/eslint-plugin-romm/rules/<name>.js` plus `<name>.test.ts`
(`RuleTester`, valid and invalid cases), registered in the plugin's `index.js`
and turned on in `eslint.config.js`. Test with
`npx vitest run eslint-plugin-romm` and `npm run typecheck:scripts`. A plain text
pattern across the repo can be a Trunk regex linter instead (a `definitions`
entry in `.trunk/trunk.yaml`).

---

## E. Verification before handoff

Run the checks that match what you touched. **Static checks don't prove a
feature works**; when UI changed, also test it in the browser. **Never
`--no-verify`.**

**Commit whatever `trunk fmt` rewrites.** A "run fmt" commit landing on top of a
PR is the single most common post-review fix in this repo. The recurring hits:
import order (Vitest before Vue, component before its sibling module), Prettier
joining a wrapped call or swapping quotes in a template string, ESLint's Vue
rules on test mocks (`vue/one-component-per-file`, array-shorthand `props`), and
mypy wanting explicit annotations on `__init__` attributes
(`self.search_url: str = ...`, `Final[float]`).

### Frontend (`frontend/`)

Run from `frontend/`:

1. `npm run typecheck`: zero errors (`vue-tsc --build`, the app and the Node tooling).
2. `trunk check`: ESLint clean on the changed files.
3. `npm run test`: zero failures (unit tests in happy-dom, and every story's `play()` and axe check in headless Chromium; needs `npx playwright install chromium` once).
4. `npm run build`: zero failures (CI sanity check).

**If you touched the backend API:** run `npm run generate:branch`, then re-`typecheck`.

**If you touched tokens** (`src/app/tokens/index.ts`): `npm run build:tokens` (also auto-runs on `predev`/`prebuild`) and confirm `tokens.css` regenerated.

**If you touched locales** (`src/locales/**`): `python3 frontend/src/locales/check_i18n_locales.py` must pass with zero missing/extra keys. See the `frontend-i18n` skill.

#### UI manual pass (when changes are visible): v2

With `uiVersion = "v2"`:

- **Golden path + edge cases:** empty, error, loading, no-permission, extreme data; plus nearby regressions.
- **Both themes:** `r-dark` and `r-light`.
- **All four input modalities:** mouse, touch, keyboard, gamepad; focus ring only on `key`/`pad`.
- **Responsive sweep:** 320px → 4K across the `useBreakpoint` tiers; overlays full-bleed on `xs`.
- **Accessibility:** contrast, keyboard reachability with no traps, aria-labels on icon-only controls.
- **Performance:** lists/grids of 1000+ items stay smooth; every `v-for` has a stable `:key`.
- **Docs:** a user-facing feature has a docs PR, and its UI links there. See "Docs links" in `frontend-components`.
- **Screenshots:** capture the change while you're in there, at least one and enough to
  convey what's different. Shoot the component or view in its real surroundings, not a
  full-page dump, and save to a temp dir outside the repo.
  See section F in `review:code-polish`.

#### Storybook (for `/lib`)

- New primitive → mandatory story with controls + at least one variant per theme; interactive ones get a `play()`.
- Modified primitive → existing story still renders and interactions still pass.
- Don't duplicate coverage between Vitest (pure logic) and Storybook `play()` (components).
- Responsive composites: sweep the Storybook viewport presets (see `frontend-input`).

### Backend (`backend/`)

Run from `backend/`:

1. `uv run pytest <path/file>`: zero failures on the tests affected by the diff. Add `-n auto` when the targets span a directory or more. Never run the whole suite locally (20+ minutes serially); see [AGENTS.md](../../../AGENTS.md) for how to pick targets. CI runs it in full.
2. `trunk fmt && trunk check`: ruff/black/isort/bandit clean (CI enforces Trunk).
3. `uv run mypy --config-file ../.trunk/configs/mypy.ini .`: zero errors across the backend (CI enforces it).
4. **If you added a migration:** `uv run alembic upgrade head` then `uv run alembic downgrade -1` to prove both directions; it must work on MariaDB **and** PostgreSQL (CI runs both).
5. **If a response schema or route signature changed:** regenerate frontend types (`npm run generate:branch`) and typecheck the frontend.
6. **If you added or widened a cache, or claimed a speedup:** put the uncached timing in the PR. See `references/caching.md` in the `backend-development` skill.

### CI gates this mirrors

`frontend.yml` (vitest, build, vue-tsc + lockfile lint), `api-types.yml` (generated API types match the backend schema), `i18n.yml` (locale check), `pytest.yml` (pytest on MariaDB, MySQL and PostgreSQL), `migrations.yml` (alembic on MariaDB and PostgreSQL), `mypy.yml` (mypy across the backend), `trunk-check.yml` (Trunk across the repo). Green locally → green in CI.

### Don't

- Open a PR without manually testing the UI when UI was touched.
- Open a PR on a UI change with an empty `Screenshots` section.
- Describe a boundary change in prose alone when a diagram would land it in one read.
- `--no-verify` on commits.
- Leave a locale key English-only, a token un-generated, or a migration one-directional.

---

---

## F. The PR description, in RomM

`review:code-polish` section F holds, with these specifics:

- Base it on `.github/PULL_REQUEST_TEMPLATE.md`. Its `Screenshots (if
applicable)` heading isn't optional for a UI change.
- Keep the AI disclosure `AI_POLICY.md` requires.
- Upload screenshots with `gh pr create --attach` as `AGENTS.md` describes. In
  Claude Code cloud sessions, which block GraphQL, send the files to the user
  to attach instead.

---

## Checklist

- [ ] `review:code-polish` checklist done
- [ ] Stack checks in E green for everything touched (typecheck/test/build,
      pytest, mypy, migrations both directions, OpenAPI regen)
- [ ] UI changes tested in the browser: both themes, all four input modalities,
      responsive sweep
- [ ] UI changes screenshotted and uploaded under the template's `Screenshots`
      heading
- [ ] `trunk fmt && trunk check` clean, with whatever fmt rewrote committed
