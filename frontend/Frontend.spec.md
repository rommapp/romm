# Frontend

The Vue 3 web UI: views, router, composables and plugins, talking to the backend over /api and /ws with types generated from its OpenAPI schema.

## folded

- e2e/support: Playwright helpers the e2e specs share
- scripts: build-time Node scripts (tokens, icons, checks)
- src/app/composables: shared composables the views and components call
- src/locales: the locale loader and its check scripts beside the translation files
- src/app/plugins: app plugin registration (router, i18n, markdown, theme)
- src/app/test-utils: vitest helpers
- src/app/types: shared type declarations
- src/app/_rom: the game page, the in-browser players and their emulator glue
