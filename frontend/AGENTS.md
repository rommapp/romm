# RomM frontend

## Layout

The UI lives under `frontend/src/`. It has its own design system (tokens), primitive library (`R*` components in `src/lib/`), universal input (mouse/touch/keyboard/gamepad), and responsive system. Everything under `frontend/src/` is imported through the `@/` alias.

One question decides where a file goes: does it know it's in RomM? If it does, it goes in `app/`. If you could paste it into another project, it goes in `lib/`. `lib` never imports from `app`, and ESLint enforces it.

| Directory                                                                      | What it holds                                                                                                                       |
| ------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------- |
| `app/_*/`, `app/games/_rom/`, `app/sign-in/_login/` and so on                  | A folder that starts with `_` is a route, and holds the page and the parts only that page uses                                      |
| `app/gallery/`, `app/game-card/`, `app/shell/` and other plain names           | Code that several routes share, in the lowest folder that contains everything using it                                              |
| `app/shared/`                                                                  | Composites with no specific domain                                                                                                  |
| `app/composables/`, `app/stores/`, `app/services/`, `app/utils/`, `app/types/` | Reusable logic, Pinia stores, and the API, cache and socket clients                                                                 |
| `app/plugins/`, `app/router/`                                                  | Router and guards (`plugins/router.ts`), route names, lazy route components                                                         |
| `app/islands/`                                                                 | Features kept apart on purpose, one folder each with its own components, composables, views, `api.ts`, `store.ts` and `owners.yaml` |
| `lib/`                                                                         | `R*` primitives, with the composables and utilities that don't know about RomM: no stores, no API calls                             |
| `lib/tokens/`, `lib/styles/`                                                   | Design tokens and the generated `styles/tokens.css`                                                                                 |
| `locales/`                                                                     | Translations, one folder per language                                                                                               |
| `__generated__/`                                                               | Types generated from the backend's OpenAPI schema. Never edited by hand                                                             |

Dependencies point one way: views and components use composables, composables use stores, stores use services.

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
npm run test                        # vitest (+ Storybook play() and a11y tests in Chromium)
npm run test:coverage               # the same, with a v8 coverage report in coverage/ (open index.html)
npm run test:e2e                    # playwright, see e2e/README.md
npm run build                       # production build
npm run generate                    # regenerate types from backend OpenAPI (backend must be running)
npm run build:tokens                # regenerate v2 tokens.css (auto on predev/prebuild)
npm run storybook                   # component library on :6006
python3 src/locales/check_i18n_locales.py   # i18n parity check
python3 src/locales/check_i18n_sorted.py    # locale keys sorted (--fix to sort)
```
