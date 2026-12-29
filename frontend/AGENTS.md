# RomM frontend

## Layout

The UI lives under `frontend/src/`. It has its own design system (tokens), primitive library (`R*` components in `src/lib/ui/`), universal input (mouse/touch/keyboard/gamepad), and responsive system. Everything under `frontend/src/` is imported through the `@/` alias.

| Directory                                                                      | What it holds                                                                                                                       |
| ------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------- |
| `lib/ui/`                                                                      | The `R*` components, grouped as in Storybook                                                                                        |
| `lib/<engine>/`                                                                | Self-contained code that does one job, such as `lib/pdf/`, which opens, prints and shows thumbnails of a PDF                        |
| `lib/a11y/`, `lib/composables/`, `lib/style/`, `lib/utils/`                    | Generic helpers that components, engines and the app share                                                                          |
| `app/_<name>/`                                                                 | One route each, in a folder named after its URL. Only code in the folder imports from it                                            |
| `app/components/`                                                              | Components several routes use, grouped by feature, plus `shared/` for cross-feature ones                                            |
| `app/layouts/`                                                                 | The shells pages render in                                                                                                          |
| `app/composables/`, `app/utils/`, `app/stores/`, `app/services/`, `app/types/` | Shared logic, helpers, Pinia stores, the API, cache and socket clients, and shared types                                            |
| `app/plugins/`, `app/router/`                                                  | Router and guards (`plugins/router.ts`), route names, lazy route components                                                         |
| `app/tokens/`, `app/styles/`                                                   | Design tokens and the generated `styles/tokens.css`                                                                                 |
| `app/islands/`                                                                 | Features kept apart on purpose, one folder each with its own components, composables, views, `api.ts`, `store.ts` and `owners.yaml` |
| `locales/`                                                                     | Translations                                                                                                                        |
| `__generated__/`                                                               | Types generated from the backend's OpenAPI schema. Never edited by hand                                                             |

Dependencies point one way: pages and components use composables, composables use stores, stores use services.

### Where a file goes

- A page is a `.page.vue` file in a `_` folder named after its URL and nested the same way, with parameters skipped. The router finds it there (`page()` in `app/router/routes.ts`), and each folder has at most one. Pages in `islands/` stay there, and their routes import them.
- Put a new file next to the code that uses it. When a second route needs it, move it up to the lowest folder they share, or to the shared folders in `app/` if they share none.
- In a big route folder, group files by the part of the page they belong to. In `app/_rom/`, each large tab has a folder (`MediaTab/`, `SaveDataTab/`), and `Player/` holds what the player pages share. The command doesn't check these groups.
- Nothing outside a `_` folder imports from inside it (`romm/no-private-route-import`).
- Code goes in `lib/` if it would make sense in an app that isn't RomM. How many places use it doesn't matter.
  - Components go in `lib/ui/` and follow the `R*` rules in the `frontend-components` skill.
  - An engine gets its own folder, `lib/<engine>/`, and takes any text as props.
  - If something has a lot of its own text, it's a screen, so it goes in `app/`.
- `lib/` imports only from `lib/`.
- Run `npm run check:folders` after adding or moving files. It names each misplaced file, where it goes and why, but doesn't move it.

| You are adding                                       | It goes in                                 | Why                                                               |
| ---------------------------------------------------- | ------------------------------------------ | ----------------------------------------------------------------- |
| The page for `/rom/:rom/ejs`                         | `app/_rom/_ejs/EmulatorJS.page.vue`        | Folders follow the URL, and `:rom` is skipped                     |
| A helper only that page uses                         | `app/_rom/_ejs/launchIntent.ts`            | It sits beside the only page that uses it                         |
| A helper several players share                       | `app/_rom/Player/scriptLoader.ts`          | The players share `_rom`, and `Player/` holds what only they use  |
| A helper only the gallery uses                       | `app/components/Gallery/releaseYears.ts`   | Several routes show the gallery, but nothing else uses the helper |
| A store the home and activity pages use              | `app/stores/activity.ts`                   | The two routes share no folder                                    |
| A generic date field                                 | `lib/ui/forms/RDateField/`                 | Any app could use it, even if only one page does today            |
| Code that opens and prints PDFs                      | `lib/pdf/`                                 | It does one job and knows nothing about RomM                      |
| The PDF viewer's toolbar, search and password prompt | `app/_rom/MediaTab/PdfViewer/`             | Most of it is RomM's own text                                     |
| A composable for RomM's top bar                      | `app/composables/useNavGlass/`, not `lib/` | It imports nothing from RomM, but it only makes sense in RomM     |

The `frontend-*` skills in `.claude/skills/` hold the detailed rules. **Read the relevant skill before editing v2 code.**

## Startup

`main.ts` does the following, in order:

1. Imports the icon font and the global stylesheets (`fonts`, `global`, `reset`, `scrollbar`).
2. Creates the app and registers plugins: Pinia, i18n, and a typed `mitt` event emitter provided as `emitter`.
3. Starts syncing the per-user localStorage namespace with the signed-in user (`setStorageUser`), synchronously, so stored preferences switch user before anything renders.
4. Provides the accessible-name labels the `R*` primitives use for their own controls (`ChromeLabelsKey`).
5. Awaits, together, the initial data (`heartbeat`, current user, config) and the locale messages. The router waits for both because the first guard resolves the page title.
6. Installs the router and mounts `#app`.

Stale chunks after a redeploy are handled once, by a guarded reload on `vite:preloadError` and on router import errors.

## Route guard

The global `beforeEach` in `app/plugins/router.ts`:

1. If the backend is unreachable, lets navigation through on cached state (a banner explains it and re-routes once the backend answers).
2. Sends everyone to `/setup` while the setup wizard is pending, and away from it afterwards.
3. Sends unauthenticated users to `/login?next=...` unless the route is auth-exempt (`login`, `setup`, `reset-password`, `register`, `pair`).
4. Checks `ROUTE_SCOPES` (for example `scan` needs `platforms.write`, `administration` needs `users.write`) against the user's OAuth scopes and sends a user without them to the 404 view.
5. Applies the route title (`meta.title` is a locale key; views that own their title call `usePageTitle`).

Guard scopes come with the user record (`auth.user.oauth_scopes`), while `useCan` reads the permissions store.

## Build plugins

`vite.config.js` loads the project's plugins from `scripts/`. `trimMdiIcons` drops every `@mdi/font` icon the source never names, and fails the build on a name joined at runtime, so write icon names in full.

## Commands (`cd frontend`)

```bash
npm install                         # install (Node 26)
npm run dev                         # dev server :3000
npm run typecheck                   # vue-tsc --build: the app, the Node tooling and the e2e suite
npm run typecheck:scripts           # Node only: scripts/, eslint-plugin-romm/, tool configs, the e2e suite
npm run check:folders               # fails if a file isn't in the folder its imports call for
npm run test                        # vitest (+ Storybook play() and a11y tests in Chromium)
npm run test:coverage               # the same, with a v8 coverage report in coverage/ (open index.html)
npm run test:e2e                    # playwright, see e2e/README.md
npm run build                       # production build
npm run generate:branch             # regenerate types from this checkout's backend, which it starts and stops
npm run generate                    # the same, from whatever backend is running on :3000
npm run build:tokens                # regenerate v2 tokens.css (auto on predev/prebuild)
npm run storybook                   # component library on :6006
python3 src/locales/check_i18n_locales.py   # i18n parity check
python3 src/locales/check_i18n_sorted.py    # locale keys sorted (--fix to sort)
```
