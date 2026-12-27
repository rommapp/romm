<script setup lang="ts">
// AppNav: the top navigation. Logo on the left, centred tab pill of
// content destinations (Home / Platforms / Collections / Search), and
// a right cluster of utility chrome (scan and conversion indicators, the
// mini player on phones, user menu).
// Highlighting is derived from `route.path`
// rather than route names so gallery subroutes (e.g. /rom/:id) still
// light up the Home tab.
//
// Library tools (Scan / Upload) are administrative actions, not content
// destinations: they live in the user menu's Library group, keeping the
// primary nav focused on browsing destinations.
import { useWindowScroll } from "@vueuse/core";
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import ScanningIndicator from "@/app/components/AppShell/ScanningIndicator.vue";
import UserMenu from "@/app/components/AppShell/UserMenu.vue";
import RommLogo from "@/app/components/shared/RommLogo.vue";
import { useNavDestinations } from "@/app/composables/useNavDestinations";
import { useNavGlass } from "@/app/composables/useNavGlass";
import { useNavTitle } from "@/app/composables/useNavTitle";
import ConvertingIndicator from "@/app/islands/conversion/components/ConvertingIndicator.vue";
import NowPlayingPill from "@/app/islands/music/components/NowPlayingPill.vue";
import { RSegmentedControl } from "@/lib";
import { useBreakpoint } from "@/lib/composables/useBreakpoint";

defineOptions({ inheritAttrs: false });

const { navEl, collapsedTitle } = useNavTitle();
const { t } = useI18n();
const { smAndDown } = useBreakpoint();

// Primary destinations + active-tab logic shared with BottomNav.
const { destinations: tabs, activeId: activeTab } = useNavDestinations();

// At the top of the page the navbar is fully transparent so the page
// bg / cover art reads cleanly. Once the user scrolls, a `::before`
// pseudo-element fades in carrying the glass surface (bg + blur). The
// blur is **static** on the pseudo, with only `opacity` transitioning
// (transitioning `backdrop-filter` directly kept the blur layer alive
// and any hover repaint nearby would flash it).
const { innerScrolled, innerGlass, handoff, threshold } = useNavGlass();
const { y: windowScrollY } = useWindowScroll();
const scrolled = computed(
  () => windowScrollY.value > threshold || innerScrolled.value,
);
</script>

<template>
  <header
    ref="navEl"
    class="r-nav-bar"
    :class="{
      'r-nav-bar--scrolled': scrolled,
      'r-nav-bar--instant': handoff,
      'r-nav-bar--glass-below': innerGlass,
    }"
  >
    <nav class="r-nav">
      <router-link to="/" class="r-nav__logo" :aria-label="t('common.home')">
        <RommLogo alt="" :width="32" />
        <RommLogo
          variant="wordmark"
          alt=""
          class="r-nav__logo-word"
          :width="70"
        />
      </router-link>

      <span
        v-if="smAndDown"
        class="r-nav__title"
        :class="{ 'r-nav__title--visible': collapsedTitle }"
        aria-hidden="true"
      >
        <span class="r-nav__title-text">{{ collapsedTitle }}</span>
      </span>

      <div class="r-nav__center">
        <RSegmentedControl
          :model-value="activeTab"
          :items="tabs"
          variant="tab"
          :aria-label="t('common.primary-navigation')"
        />
      </div>

      <div class="r-nav__right">
        <ScanningIndicator />
        <ConvertingIndicator />
        <NowPlayingPill v-if="smAndDown" />
        <UserMenu />
      </div>
    </nav>
  </header>
</template>

<style scoped>
/* Fixed full-width strip. Transparent at rest so the page bg / cover
   art reads naturally; gains the glass surface once the user scrolls.
   The glass (bg + blur) lives on a `::before` pseudo-element so we
   can transition only its **opacity** between scrolled / not-scrolled
   instead of transitioning `backdrop-filter` directly. Transitioning
   backdrop-filter is notoriously expensive: the browser keeps the
   blur layer "alive" the whole time and any nearby hover repaint
   invalidates it, producing a one-frame flicker. Static blur +
   opacity-only transition keeps the compositor layer stable. */
.r-nav-bar {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  z-index: 100;
  height: var(--r-nav-h);
  padding: var(--r-safe-t) var(--r-safe-r) 0 var(--r-safe-l);
  /* Solid only in iOS browser tabs (global.css): Safari tints the status bar
     from this element's own colour and keeps it once seen. */
  background: var(--r-nav-bar-solid-bg, transparent);
  border-bottom: 1px solid transparent;
  transition: border-color var(--r-motion-med) var(--r-motion-ease-out);
}
.r-nav-bar::before {
  content: "";
  position: absolute;
  inset: 0;
  background: var(--r-glass-bar-bg);
  backdrop-filter: var(--r-glass-bar-filter);
  opacity: 0;
  pointer-events: none;
  z-index: -1;
  transition: opacity var(--r-motion-med) var(--r-motion-ease-out);
}
.r-nav-bar--scrolled::before {
  opacity: 1;
}
.r-nav-bar--scrolled {
  border-bottom-color: var(--r-color-border);
}
/* The glass is handed to a pinned toolbar below and back (useNavGlass). */
.r-nav-bar--instant,
.r-nav-bar--instant::before {
  transition: none;
}
.r-nav-bar--glass-below {
  border-bottom-color: transparent;
}
.r-nav-bar--glass-below::before {
  opacity: 0;
}

/* Grid `1fr auto 1fr` keeps the tab pill geometrically centred on the
   viewport regardless of the side clusters' widths. With flex +
   justify-content:center the pill drifts whenever logo and right
   cluster differ in size. The 1fr side columns absorb the imbalance
   so the middle column stays anchored at the viewport's true centre. */
.r-nav {
  height: 100%;
  width: 100%;
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  padding: 0 var(--r-row-pad);
  gap: 0;
  container: r-nav / inline-size;
}

.r-nav__logo {
  display: flex;
  align-items: center;
  gap: 10px;
  text-decoration: none;
  color: var(--r-color-fg);
  flex-shrink: 0;
  justify-self: start;
  transition: filter var(--r-motion-med) var(--r-motion-ease-out);
}
.r-nav__logo:hover,
.r-nav__logo:focus-visible {
  filter: drop-shadow(
    0 0 6px color-mix(in srgb, var(--r-color-brand-primary) 55%, transparent)
  );
}
.r-nav__logo:focus-visible {
  outline: none;
}

.r-nav__logo-word {
  height: 22px;
  object-fit: contain;
  object-position: top;
}

.r-nav__center {
  display: flex;
  justify-content: center;
}

.r-nav__center :deep(.r-segmented-control__indicator) {
  background: color-mix(
    in srgb,
    var(--r-color-brand-primary) 14%,
    var(--r-color-surface)
  );
}
.r-nav__center :deep(.r-segmented-control__btn--active),
.r-nav__center :deep(.r-segmented-control__btn--active:hover) {
  color: var(--r-color-brand-primary);
  font-weight: var(--r-font-weight-medium);
}

.r-nav__right {
  display: flex;
  align-items: center;
  gap: 10px;
  justify-self: end;
}

/* Primary destinations move to BottomNav on phones and small tablets. */
html[data-bp~="sm-and-down"] .r-nav {
  grid-template-columns: auto minmax(0, 1fr) auto;
}
html[data-bp~="sm-and-down"] .r-nav__center {
  display: none;
}
/* Explicit columns, so a hidden logo doesn't shift its neighbours. */
html[data-bp~="sm-and-down"] .r-nav__title {
  grid-column: 2;
}
html[data-bp~="sm-and-down"] .r-nav__right {
  grid-column: 3;
}

/* The wordmark stays on the tablet range but drops on the tightest
   phones so the isotipo + user cluster have room. */
html[data-bp~="xs"] .r-nav__logo-word {
  display: none;
}
html[data-bp~="xs"] .r-nav__right {
  gap: var(--r-space-2);
}

.r-nav__title {
  min-width: 0;
  padding: 0 var(--r-space-3);
  container-type: inline-size;
  white-space: nowrap;
  text-align: center;
  color: var(--r-color-fg-heading);
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-bold);
  opacity: 0;
  transition: opacity var(--r-motion-med) var(--r-motion-ease-out);
}
.r-nav__title--visible {
  opacity: 1;
}
.r-nav__title-text {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
}
/* Too narrow to read: show nothing rather than a clipped letter. */
@container (width < 48px) {
  .r-nav__title-text {
    visibility: hidden;
  }
}

/* The mini player beside status pills: drop decoration before controls.
   Widths are the nav's content box. */
@container r-nav (width < 800px) {
  .r-nav__right:has(.r-np-pill):has(.r-nav-status) :deep(.r-user) {
    padding: 3px !important;
  }
  .r-nav__right:has(.r-np-pill):has(.r-nav-status) :deep(.r-user__name),
  .r-nav__right:has(.r-np-pill):has(.r-nav-status) :deep(.r-user__chevron) {
    display: none;
  }
  .r-nav:has(.r-np-pill):has(.r-nav-status) .r-nav__logo-word {
    display: none;
  }
}
@container r-nav (width < 440px) {
  .r-nav__right:has(.r-np-pill):has(.r-nav-status ~ .r-nav-status)
    :deep(.r-nav-status-pill__counter) {
    display: none;
  }
}
@container r-nav (width < 380px) {
  .r-nav__right:has(.r-np-pill) :deep(.r-nav-status-pill__counter) {
    display: none;
  }
}
@container r-nav (width < 320px) {
  .r-nav:has(.r-np-pill):has(.r-nav-status ~ .r-nav-status) .r-nav__logo {
    display: none;
  }
}
@media (prefers-reduced-motion: reduce) {
  .r-nav__title {
    transition: none;
  }
}
</style>
