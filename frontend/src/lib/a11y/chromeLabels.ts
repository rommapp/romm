// Accessible names for controls a primitive renders on its own behalf: a
// dialog's close button, a chip's remove X, a date field's steppers. Not
// caller-supplied content, and a per-instance prop for each would have to be
// passed at every call site to do anything (the `closeLabel` / `clearLabel`
// props that predate this never were, so they rendered English everywhere).
//
// So the app provides one bundle of i18n-backed getters, read during the
// consuming component's render so a locale switch propagates. `inject` is
// plain Vue, keeping the library free of i18n; unprovided, English applies.
import { inject } from "vue";
import type { InjectionKey } from "vue";

export interface ChromeLabels {
  /** Dismiss affordance on dialogs, drawers and the carousel. */
  close: string;
  /** A dialog's built-in Cancel button. */
  cancel: string;
  /** Reset affordance on text, select and combobox fields. */
  clear: string;
  /** Per-item removal on chips and multi-select values. */
  remove: string;
  /** Select-all entry in a multi-select's option list. */
  all: string;
  /** Carousel step controls. */
  previous: string;
  next: string;
  /** Date field: the picker toggle, its steppers and the today shortcut. */
  datePicker: string;
  previousYear: string;
  previousMonth: string;
  nextMonth: string;
  nextYear: string;
  today: string;
  /** Tooltip over an empty field that must be filled in. */
  required: string;
  /** A select's filter field. */
  search: string;
  /** A select with nothing to list. */
  noOptions: string;
  /** Document viewer: the page field, and each thumbnail's name before its number. */
  page: string;
  firstPage: string;
  previousPage: string;
  nextPage: string;
  lastPage: string;
  zoomIn: string;
  zoomOut: string;
  download: string;
  print: string;
  toggleSidebar: string;
  readingProgress: string;
  /** Document viewer: its search options and result. */
  matchCase: string;
  wholeWords: string;
  noResults: string;
  /** Document viewer: a protected document. */
  password: string;
  passwordNeeded: string;
  passwordWrong: string;
  unlock: string;
  /** Document viewer: a document it cannot show. */
  documentTooLong: string;
  documentLoadFailed: string;
  /** Accessible name for a stepper, e.g. "Step 2 of 5". */
  step: (current: number, total: number) => string;
}

export const DEFAULT_CHROME_LABELS: ChromeLabels = {
  close: "Close",
  cancel: "Cancel",
  clear: "Clear",
  remove: "Remove",
  all: "All",
  previous: "Previous",
  next: "Next",
  datePicker: "Date picker",
  previousYear: "Previous year",
  previousMonth: "Previous month",
  nextMonth: "Next month",
  nextYear: "Next year",
  today: "Today",
  required: "Required",
  search: "Search",
  noOptions: "No options",
  page: "Page",
  firstPage: "First page",
  previousPage: "Previous page",
  nextPage: "Next page",
  lastPage: "Last page",
  zoomIn: "Zoom in",
  zoomOut: "Zoom out",
  download: "Download",
  print: "Print",
  toggleSidebar: "Toggle sidebar",
  readingProgress: "Reading progress",
  matchCase: "Match case",
  wholeWords: "Whole words",
  noResults: "No results",
  password: "Password",
  passwordNeeded: "This document is protected by a password",
  passwordWrong: "Wrong password. Try again.",
  unlock: "Unlock",
  documentTooLong:
    "This document has too many pages to show here. Download it to read it.",
  documentLoadFailed: "Unable to load document",
  step: (current, total) => `Step ${current} of ${total}`,
};

export const ChromeLabelsKey: InjectionKey<ChromeLabels> =
  Symbol("RChromeLabels");

/** Read the injected bundle, falling back to English. */
export function useChromeLabels(): ChromeLabels {
  return inject(ChromeLabelsKey, DEFAULT_CHROME_LABELS);
}
