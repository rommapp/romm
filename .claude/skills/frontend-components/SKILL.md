---
name: frontend-components
description: Building or modifying components in the RomM v2 frontend (frontend/src/). Use when creating/editing v2 primitives (R* components in src/lib/ui/), shared composites, or feature composites. Covers the three-tier model, file/folder conventions, SFC structure, import order, barrels, Storybook requirements, (?) links to the docs site, and v2 anti-patterns. Trigger on any work under frontend/src/.
---

# RomM Frontend v2: Component Constitution

This governs work inside `frontend/src/`. v2 is the only UI.

> Official language for all code, comments, identifiers, `.md`, and commit/PR messages: **English**.

Related skills: `frontend-theming` (tokens/colors), `frontend-input` (focus/gamepad/responsive), `frontend-patterns` (errors/loading/forms/permissions/confirmations), `frontend-i18n`, `review-polish`.

---

## Premises (stable)

1. **Three component tiers** (below).
2. **Shared resources are canonical.** Pinia stores, API services, OpenAPI types (`src/__generated__/`), locales, utils: v2 _imports_ them, never forks them. Additive changes to shared resources are allowed; changing a shared store API to work around a v2 call-site issue is not.
3. **TypeScript strict.** Zero `any` (justify with a comment if unavoidable). No `as unknown as ...`; fix the source or define an intermediate type.
4. **Universal substitution.** When an `R*` primitive exists, use it. If it doesn't, create or extend it. Never drop to raw HTML when a primitive applies.
5. **Attribute forwarding contract.** A primitive whose root is polymorphic (`<component :is>`) or that forwards to an inner element uses `defineOptions({ inheritAttrs: false })` + `v-bind="$attrs"` + slot passthrough, so call-site attrs and listeners land on the intended node instead of vanishing silently.
6. **Layout in scoped CSS against tokens.** v2 uses no utility-class framework and no component library: no Tailwind, no Vuetify. Write `display: flex` / `gap: var(--r-space-*)` in the component's own `<style scoped>`. Recurring structure becomes a primitive (`RList`, `RToolbar`, `RCollapsible`, `RVirtualScroller`), not a repeated block of classes.
7. **Accessibility & performance** are requirements: semantic HTML, focus management, contrast, ARIA on icon-only controls; lazy-load heavy views, virtualize large lists, stable `:key` on every `v-for`.

---

## The three tiers

| Tier                  | Path                                                                                     | Prefix         | Stores/services/router/emitter/i18n | Story     | Domain knowledge                  |
| --------------------- | ---------------------------------------------------------------------------------------- | -------------- | ----------------------------------- | --------- | --------------------------------- |
| **Primitive**         | `src/lib/ui/`                                                                            | `R*` mandatory | **No**                              | Mandatory | None                              |
| **Shared composite**  | `src/app/components/shared/`                                                             | no prefix      | Yes                                 | Optional  | Cross-feature, no specific domain |
| **Feature composite** | In the route's `_` folder, or `src/app/components/<feature>/` when several routes use it | no prefix      | Yes                                 | Optional  | Feature-specific                  |

"Where a file goes" in `frontend/AGENTS.md` has the placement rules, and `npm run check:folders` checks them. `src/lib/` also holds engines (`src/lib/<engine>/`, such as `src/lib/pdf/`): self-contained code that does one job. They keep the primitive boundaries below but need no `R` prefix, story or barrel export.

### A component is a primitive only if all three hold

1. Does not depend on stores, services, router, or emitter.
2. No knowledge of a product domain (ROM, Platform, Collection, User…). `RAvatar` yes, `UserAvatar` no.
3. Its API can be described without naming features: generic props/slots/events.

If any fails: **shared composite** if generic across features, **feature composite** if owned by one feature. Edge cases get raised to the user, not auto-decided. Consumer count never demotes a primitive.

### Primitive boundaries

- **Can use**: tokens, other primitives, Vue, generic composables (`useInputModality`, `useGridNav`, `useEscapable`).
- **Cannot use**: Pinia stores, API services, `emitter`, `router` (a `RouterLink` may be accepted as a prop), `i18n` directly. **No `$t()` in primitives**: text comes via props or slots. ESLint enforces the import side for `src/lib` (`no-restricted-imports` for packages, `import-x/no-restricted-paths` for app modules). Domain knowledge that is not an import (a hardcoded `/assets/...` path, domain-named props) still needs review.
- **Chrome labels** are the exception to "via props": the accessible name
  of a control the primitive renders for itself (a dialog's close button, a
  chip's remove X, a date field's steppers, a stepper's "Step 2 of 5") is
  not caller-supplied content, and a per-instance prop for it has to be
  passed at every call site to have any effect. Read them from
  `useChromeLabels()` (`lib/a11y/chromeLabels.ts`), which the app fills with
  translations via `app.provide` and which falls back to English when
  unprovided. Never hard-code an `aria-label` string (including a bound
  literal like `:aria-label="'Close'"`) or an English prop default in
  `lib/`. A label prop may still exist as a per-instance override,
  defaulting to `undefined` so it resolves through the bundle.

---

## File & folder conventions

- **Primitive**: one per folder in its `src/lib/ui/` group: `RFoo/RFoo.vue`, `RFoo/RFoo.stories.ts`, `RFoo/index.ts`, optional `RFoo/types.ts`.
- **Composite**: flat `.vue` if one file suffices; a folder with the same internal structure (no story required) if it has sub-pieces.
- **Barrel**: `src/lib/index.ts` re-exports every primitive; update it when a new primitive ships. Composites are imported directly by path; no barrel. No single-file `index.ts` that just re-exports to shorten a path.

### SFC structure

- `<script setup lang="ts">` always.
- `defineOptions({ inheritAttrs: false })` on every wrapper, paired with `v-bind="$attrs"` and slot passthrough (without the bind, attrs vanish silently).
- Props via `defineProps<Props>()` (interface), never runtime declarations. Emits via `defineEmits<{...}>()`. Slots with payload via `defineSlots<{}>()`.
- Order: `<script setup>` → `<template>` → `<style scoped>`. Unscoped `<style>` (teleport overrides only) goes after the scoped block.
- ESLint enforces `lang="ts"`, `<script setup>`, block order, and type-based `defineProps`/`defineEmits` on `src/**/*.vue`.

### Import order & aliases

```ts
// 1. External
// 2. v2 primitives
import { computed, ref } from "vue";
import type { SimpleRom } from "@/__generated__";
// 4. v2 feature siblings
import GameCard from "@/app/components/GameCard/GameCard.vue";
// 3. v2 composables / shared
import { useCan } from "@/app/composables/useCan";
// 5. Canonical shared resources
import storeAuth from "@/app/stores/auth";
import { RButton, RDialog } from "@/lib";
```

- `@/lib`: primitives barrel. `@/...`: anything else under `src/`. Never relative paths (`../../foo`) when an alias exists.
- Shared types live in `src/app/types/`; backend types come from `src/__generated__/`.

### Composables

- `use` prefix; single named export from `useFoo/index.ts`; fully typed args/return; no side effects on module load (init on first call).

### Console logging

- `console.error` allowed for production-visible errors. `console.log`/`console.warn` must not ship. `console.debug` is dev-only; remove before PR.

---

## Storybook (mandatory for `/lib`)

- Every primitive ships at least one story with controls and at least one variant per theme.
- A new interactive primitive that warrants gamepad navigation ships a `play()` interaction.
- Modified primitive: existing story must still render and its interactions still pass.
- `npm run test` runs Vitest **and** story `play()` functions via `composeStories`. Don't duplicate coverage between Vitest (pure logic) and Storybook `play()` (components).
- **Responsive QA:** `.storybook/rommViewports.ts` + viewport globals in `preview.ts`; see `frontend-input` for `data-bp` vs iframe width.

---

## Docs links

A (?) icon opens the matching page of docs.romm.app in a new tab. Add one to any screen, section, setting group or dialog that has its own page or heading in the docs. An (i) icon is different: it explains something in place.

**Adding one:** add the page or heading to `app/utils/docsLinks.ts`, then use its key.

- In a `SettingsSection` or `SettingsSubsection`, set the `docs` prop.
- In an `RDialog`, use `<DocsLink dialog>` in the `header-actions` slot.
- Anywhere else, use `<DocsLink docs="..." :topic="..." />`, where `topic` is the translated name of what it documents.

**Placing it:**

- In a heading row, at the far right, before any status tag or button.
- In a toolbar, before the action buttons.
- On a table, in the `header.actions` slot. `RTable` hides its header on `xs`, so show the link beside the search field there.
- In an empty state or dropzone, in the `corner` slot.
- For a tab, inside its panel. Never put it in the tab strip.
- Never inside a button or another link, including the field of an `RSelect`.

Check every state of the panel (empty, filled and phone width), since each one can need its own spot. If the docs don't cover the feature yet, open the docs PR first.

---

## Anti-patterns (beyond what the premises already say)

1. Don't change shared store APIs to work around a v2 call-site issue. (Fix the call site; the Gallery lesson was calling `romsStore.reset()` from the view, not adding `_fetchSeq` to the store.)
2. Don't drop to inline role checks; always go through `useCan` (see `frontend-patterns`).
3. Don't reinvent a surface: dialog/menu/popover/card all go through their primitive; special cases become a new prop, not a parallel surface.
4. Don't hand-roll a `<form>`; use `RForm`.
5. Don't add backwards-compat shims inside v2: delete removed code; no `// removed`, no renamed-but-unused exports, no deprecated wrappers that just call the new function.
6. Don't write redundant tests; never `--no-verify` on commits.

**Allowed (often misread):** modifying shared stores/services/utils _additively_; creating v2-only composables; importing from `src/__generated__/`.

---

## Known debt (focused follow-ups)

- **Left over from v1**: drop `.r-*` scope classes (tokens move to `:root`); simplify `useUISettings` sync; drop the color-string→tone collapser in `NotificationHost`; remove the Vuetify rule arrays in `app/stores/users.ts`; remove the `@deprecated` gallery-list state in `app/stores/roms.ts` once its remaining v2 callers move to `useGalleryRoms`.
