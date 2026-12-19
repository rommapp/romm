import { watch } from "vue";
import { createI18n } from "vue-i18n";

type LocaleModule = { default: Record<string, string> };

const FALLBACK_LOCALE = "en_US";

// Written by the language selector via `useLocalStorage`, so it holds the
// raw locale name.
const STORED_LOCALE_KEY = "settings.locale";

const localeModules = import.meta.glob<LocaleModule>("./*/**/*.json");

const modulesByLocale = new Map<
  string,
  Map<string, () => Promise<LocaleModule>>
>();
for (const [path, load] of Object.entries(localeModules)) {
  const [, locale, namespace] =
    path.match(/\.\/([A-Za-z0-9-_]+)\/([A-Za-z0-9-_]+)\.json$/i) ?? [];
  if (!locale || !namespace) continue;

  if (!modulesByLocale.has(locale)) modulesByLocale.set(locale, new Map());
  modulesByLocale.get(locale)?.set(namespace, load);
}

export const availableLocales: readonly string[] = [...modulesByLocale.keys()];

// Czech strings carry either "zero | one | 2-4 | 5+" forms or just
// "one | other"; vue-i18n indexes the segments without bounds checks.
export function czechPluralIndex(choice: number, choicesLength: number) {
  if (choicesLength === 2) return choice === 1 ? 0 : 1;
  if (choice === 0) return 0;
  if (choice === 1) return 1;
  return choice >= 2 && choice <= 4 ? 2 : 3;
}

// Four-form messages reserve their first segment for an explicit zero.
export function ukrainianPluralIndex(choice: number, choicesLength: number) {
  if (choicesLength <= 1) return 0;
  const count = Math.abs(choice);
  if (choicesLength === 2) return count === 1 ? 0 : 1;
  if (choicesLength === 4 && count === 0) return 0;
  const offset = choicesLength === 4 ? 1 : 0;
  const ones = count % 10;
  const lastTwo = count % 100;
  if (ones === 1 && lastTwo !== 11) return offset;
  if (
    Number.isInteger(count) &&
    ones >= 2 &&
    ones <= 4 &&
    (lastTwo < 12 || lastTwo > 14)
  )
    return offset + 1;
  return offset + 2;
}

const i18n = createI18n({
  legacy: false,
  locale: FALLBACK_LOCALE,
  fallbackLocale: FALLBACK_LOCALE,
  messages: {},
  pluralRules: { cs_CZ: czechPluralIndex, uk_UA: ukrainianPluralIndex },
});

// Picks the first available locale matching the browser's preferences, exact
// region first ("en-GB" -> "en_GB"), then language only ("fr" -> "fr_FR").
export function matchPreferredLocale(
  preferred: readonly string[],
  available: readonly string[],
): string | undefined {
  for (const pref of preferred) {
    const normalized = pref.replaceAll("-", "_").toLowerCase();
    const exact = available.find((l) => l.toLowerCase() === normalized);
    if (exact) return exact;
    const base = normalized.split("_")[0];
    const partial = available.find(
      (l) => l.toLowerCase().split("_")[0] === base,
    );
    if (partial) return partial;
  }
  return undefined;
}

const pendingLocales = new Map<string, Promise<void>>();

// Fetches every namespace of a language and registers them as one message
// bundle. Memoized, so repeated calls (a language toggled back and forth)
// reuse the first load.
export function loadLocale(locale: string): Promise<void> {
  const pending = pendingLocales.get(locale);
  if (pending) return pending;

  const namespaces = modulesByLocale.get(locale);
  if (!namespaces) return Promise.resolve();

  const loading = (async () => {
    const messages: Record<string, Record<string, string>> = {};

    await Promise.all(
      [...namespaces].map(async ([namespace, load]) => {
        try {
          messages[namespace] = (await load()).default;
        } catch (error) {
          // A namespace that fails to load (a stale chunk after a redeploy)
          // must not hold up the app: the rest of the UI still translates,
          // and the missing keys fall back to their key names.
          console.error(
            `Error loading ${locale}/${namespace} messages:`,
            error,
          );
        }
      }),
    );

    i18n.global.setLocaleMessage(locale, messages);
  })();

  pendingLocales.set(locale, loading);
  return loading;
}

// Namespaces are separate chunks, so messages only land a tick or two after
// this module evaluates. Bootstrap awaits the two bundles the first paint can
// need before installing the router: the navigation guard translates the
// route title on the very first navigation, and without messages it would
// write the raw key to the tab. Other languages load when switched to.
export const localesReady = Promise.all([
  loadLocale(FALLBACK_LOCALE),
  loadLocale(
    // Read at module load, before anyone is signed in.
    // eslint-disable-next-line romm/no-unscoped-local-storage
    localStorage.getItem(STORED_LOCALE_KEY) ||
      matchPreferredLocale(navigator.languages, availableLocales) ||
      FALLBACK_LOCALE,
  ),
]);

const RTL_LANGUAGES = new Set([
  "ar",
  "ckb",
  "dv",
  "fa",
  "he",
  "ps",
  "ur",
  "yi",
]);

export function localeDirection(locale: string): "ltr" | "rtl" {
  return RTL_LANGUAGES.has((locale.split(/[-_]/)[0] ?? "").toLowerCase())
    ? "rtl"
    : "ltr";
}

watch(i18n.global.locale, (locale) => {
  void loadLocale(locale);
});

// Layout CSS uses logical properties, so `dir` alone mirrors the UI.
watch(
  i18n.global.locale,
  (locale) => {
    // Not toBrowserLocale: its calendar extension is for Intl, not the page language.
    document.documentElement.lang = locale.replace("_", "-");
    document.documentElement.dir = localeDirection(locale);
  },
  { immediate: true },
);

export default i18n;
