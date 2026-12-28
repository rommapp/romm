// Translated backing for the v2 library's chrome labels (see
// `@/lib/a11y/chromeLabels`). Primitives may not touch i18n, so the app
// builds the bundle here and provides it once.
//
// Each property is a getter, so `t` runs inside the reading component's
// render effect and a locale switch re-renders the labels. Utility code is
// allowed to call i18n.global directly, as `validation.ts` does.
import type { ChromeLabels } from "@/lib/a11y/chromeLabels";
import i18n from "@/locales";

const t = (key: string) => i18n.global.t(key);

export function createChromeLabels(): ChromeLabels {
  return {
    get close() {
      return t("common.close");
    },
    get cancel() {
      return t("common.cancel");
    },
    get clear() {
      return t("common.clear");
    },
    get remove() {
      return t("common.remove");
    },
    get all() {
      return t("common.all");
    },
    get previous() {
      return t("common.previous");
    },
    get next() {
      return t("common.next");
    },
    get datePicker() {
      return t("common.date-picker");
    },
    get previousYear() {
      return t("common.previous-year");
    },
    get previousMonth() {
      return t("common.previous-month");
    },
    get nextMonth() {
      return t("common.next-month");
    },
    get nextYear() {
      return t("common.next-year");
    },
    get today() {
      return t("common.today");
    },
    get required() {
      return t("common.required");
    },
    get search() {
      return t("common.search");
    },
    get noOptions() {
      return t("common.no-options");
    },
    get page() {
      return t("common.page");
    },
    get firstPage() {
      return t("common.first-page");
    },
    get previousPage() {
      return t("common.previous-page");
    },
    get nextPage() {
      return t("common.next-page");
    },
    get lastPage() {
      return t("common.last-page");
    },
    get zoomIn() {
      return t("common.zoom-in");
    },
    get zoomOut() {
      return t("common.zoom-out");
    },
    get download() {
      return t("common.download");
    },
    get print() {
      return t("common.print");
    },
    get toggleSidebar() {
      return t("rom.pdf-toggle-sidebar");
    },
    get readingProgress() {
      return t("rom.reading-progress");
    },
    get matchCase() {
      return t("rom.pdf-match-case");
    },
    get wholeWords() {
      return t("rom.pdf-whole-words");
    },
    get noResults() {
      return t("common.no-results");
    },
    get password() {
      return t("login.password");
    },
    get passwordNeeded() {
      return t("rom.pdf-password-needed");
    },
    get passwordWrong() {
      return t("rom.pdf-password-wrong");
    },
    get unlock() {
      return t("rom.unlock");
    },
    get documentTooLong() {
      return t("rom.manual-too-long");
    },
    get documentLoadFailed() {
      return t("rom.manual-load-failed");
    },
    step: (current, total) =>
      i18n.global.t("common.step-of", { current, total }),
  };
}
