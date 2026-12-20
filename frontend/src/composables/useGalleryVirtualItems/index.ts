// useGalleryVirtualItems turns the gallery's structural state (mode,
// total, charIndex, columns) into a flat list of body `GalleryItem`s
// that an RVirtualScroller can render with one slot per kind.
//
// Header and toolbar are NOT in this list. They live in the
// scroller's `#prepend` and `#sticky` slots so `position: sticky`
// handles pinning natively (no JS scroll tracking, no jitter).
//
// Performance contract: this composable is STRUCTURAL; it only
// depends on layout / groupBy / total / charIndex / columns /
// loadingInitial. It does NOT read the loaded ROMs (`byPosition`).
// Per-row slot data is resolved by the view at render time via
// `store.getRomAt(position)`, which scopes Vue's reactivity to the
// specific row that holds the resolved position. A window fetch that
// lands 72 ROMs only re-renders up to ⌈72/cols⌉ rows, not the entire
// virtualItems array.
//
// Re-pack handling: a measured cover ratio change bumps `ratioVersion`, which
// re-runs the build. Two things keep that cheap so a fast scroll through a
// huge library doesn't thrash:
//   * Structural sharing: unchanged item objects are reused from the previous
//     build (keyed by their stable `key`), so a bump only allocates the rows
//     that actually reflowed (paired with the scroller's `get-item-key`, Vue
//     then moves the rest instead of remounting their cards).
//   * Linear letter assignment: flat rows get their letters in one merge pass
//     over the sorted ranges (`assignFlatRowLetters`), not a per-row scan.
//
// The jump strip is index-based: `letterToIndex` maps each
// available letter to the index of its first item in `virtualItems`,
// fed straight into `RVirtualScroller.scrollToIndex(idx)`.
// `availableLetters` derives from the server's `charIndex` so every
// letter that exists in the gallery is clickable, even if its window
// hasn't been fetched yet.
import {
  computed,
  toValue,
  type ComputedRef,
  type MaybeRefOrGetter,
  type Ref,
} from "vue";
import {
  LIST_ROW_HEIGHT_PX,
  listRowHeight,
} from "@/components/Gallery/listColumns";
import type { GroupByMode, LayoutMode } from "../useGalleryMode";
import type { GalleryItem } from "./types";

export type { GalleryItem, GalleryItemKind } from "./types";

// Row chrome below the cover art added to the cover box height to get a
// grid row's total height: 7px gap + 16px label + 18px bottom padding = 41.
const ROW_CHROME_PX = 41;
// Reference card-art width the row height is derived from when the caller
// doesn't pass one (md gallery card). Height = width / ratio + chrome.
const REFERENCE_COVER_WIDTH_PX = 158;
// Box-art default, matching v1's `getAspectRatio` for `cover_path`.
const DEFAULT_COVER_RATIO = 2 / 3;

// Fixed heights for the item kinds that DON'T depend on the boxart
// aspect ratio. Row / skeleton-row are computed per-style (see
// `getItemHeight`). Values match the rendered geometry in the gallery
// views' CSS:
//   * letter-header: 20px top + 16px text + 12px bottom = 48 (→ 56 for air).
//   * load-more / empty: rendered button / centered text.
//   * list-row / skeleton-list-row: token-derived `LIST_ROW_HEIGHT_PX`.
const FIXED_HEIGHT_BY_KIND: Partial<Record<GalleryItem["kind"], number>> = {
  "letter-header": 56,
  "skeleton-list-row": LIST_ROW_HEIGHT_PX,
  "load-more": 80,
  empty: 240,
};

/** Total height of a grid row for a cover aspect ratio + card width. The
 *  cover box height is `width / ratio` (matches the card's `aspect-ratio`
 *  rule); chrome is the label + gaps below it. Exported for unit tests. */
export function galleryRowHeight(
  ratio: number = DEFAULT_COVER_RATIO,
  cardWidth: number = REFERENCE_COVER_WIDTH_PX,
): number {
  return Math.round(cardWidth / ratio) + ROW_CHROME_PX;
}

/** Flow-pack a contiguous run of positions into width-filling rows: each
 *  card is `cardHeight * ratio` wide and wraps when it would overflow (an
 *  over-wide card gets its own row). Pure; `ratioAt` applies its own default. */
export function packFlowRows(
  start: number,
  end: number,
  rowWidth: number,
  cardHeight: number,
  gap: number,
  ratioAt: (position: number) => number,
): Array<{ start: number; end: number }> {
  const rows: Array<{ start: number; end: number }> = [];
  if (end <= start) return rows;
  let rowStart = start;
  let acc = 0;
  for (let p = start; p < end; p++) {
    const w = cardHeight * ratioAt(p);
    if (p === rowStart) {
      acc = w;
      continue;
    }
    const next = acc + gap + w;
    if (next > rowWidth) {
      rows.push({ start: rowStart, end: p });
      rowStart = p;
      acc = w;
    } else {
      acc = next;
    }
  }
  rows.push({ start: rowStart, end });
  return rows;
}

interface Options {
  layout: Ref<LayoutMode> | ComputedRef<LayoutMode>;
  groupBy: Ref<GroupByMode> | ComputedRef<GroupByMode>;
  /** Total count of ROMs in the active gallery (server-provided). */
  total: Ref<number> | ComputedRef<number>;
  /** Letter → first-position map from the server. Backend ships letters
   * lowercase / digits: `availableLetters` and the row letter sets
   * normalise to the `# A-Z @` buckets. */
  charIndex: Ref<Record<string, number>> | ComputedRef<Record<string, number>>;
  /** True when `charIndex` holds section labels (a year, a platform) kept as
   *  sent. The rest of this composable still calls each group a "letter". */
  sections?: Ref<boolean> | ComputedRef<boolean>;
  /** Current column count for grid modes (responsive). */
  columns: Ref<number> | ComputedRef<number>;
  /** True while the very first window is in flight (no `total` yet). */
  loadingInitial: ComputedRef<boolean>;
  /** Empty-state message used when the page resolves with zero results. */
  emptyMessage: Ref<string> | ComputedRef<string>;
  /** "Not found" overrides every body kind with a single empty row. */
  notFound?: Ref<boolean> | ComputedRef<boolean>;
  /** Override the not-found message (defaults to emptyMessage). */
  notFoundMessage?: Ref<string> | ComputedRef<string>;
  /** Skeleton row count while loading the first window. */
  skeletonRowCount?: number;
  /** Fixed card-art height in px, shared by every card so every row has the
   *  same height. Defaults to the md footprint (158px / (2/3) → 237px). */
  cardHeight?: MaybeRefOrGetter<number>;
  /** Usable px width of a row (container minus gutters / jump strip). */
  rowWidth?: MaybeRefOrGetter<number>;
  /** Horizontal gap between cards in px (default 12). */
  gap?: MaybeRefOrGetter<number>;
  /** Natural cover ratio (w / h) for a position (card width =
   *  `cardHeight * ratioAt(p)`). Falls back to `fallbackRatio` until the
   *  image is measured. */
  ratioAt?: (position: number) => number;
  /** Ratio to pack an unmeasured position at. Must be the ratio its card
   *  actually paints, which is the active boxart style's box ratio: a card
   *  with no artwork paints its placeholder at that ratio and never
   *  measures, and one waiting on its image paints there until it loads.
   *  Defaults to box art (2/3). */
  fallbackRatio?: MaybeRefOrGetter<number> | undefined;
  /** Bump to force a re-pack when measured ratios change (Vue tracks it). */
  ratioVersion?: Ref<number> | ComputedRef<number>;
  /** Px of detail panel the list row at `position` settles at (0 for the
   *  rest), so the rows below an open one sit clear of it. The frames on the
   *  way there are the scroller's `offsetShift`, not a height change. */
  listSettledDetail?: (position: number) => number;
}

// `#` (digits) before A and `@` (other first characters) after Z.
export const ALPHABET = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ@".split("");

function normaliseBackendLetter(raw: string): string {
  if (!raw) return "@";
  const c = raw.charAt(0).toUpperCase();
  if (/[A-Z]/.test(c)) return c;
  if (/[0-9]/.test(c)) return "#";
  return "@";
}

export interface LetterRange {
  letter: string;
  start: number;
  end: number; // exclusive
}

function buildLetterRanges(
  charIndex: Record<string, number>,
  total: number,
  sections = false,
): LetterRange[] {
  const entries = Object.entries(charIndex)
    .map(
      ([group, off]) =>
        [sections ? group : normaliseBackendLetter(group), off] as const,
    )
    .sort((a, b) => a[1] - b[1]);
  const ranges: LetterRange[] = [];
  for (const [i, [letter, start]] of entries.entries()) {
    const end = entries[i + 1]?.[1] ?? total;
    // Backend may collapse multiple raw letters into "#" (digits, etc.);
    // merge into the previous range rather than emit duplicates.
    const last = ranges[ranges.length - 1];
    if (last && last.letter === letter) {
      last.end = end;
      continue;
    }
    ranges.push({ letter, start, end });
  }
  return ranges;
}

/** Assign each flat-packed row the letters its position range overlaps, in a
 *  single linear pass. Rows and ranges are both ascending, so one advancing
 *  `base` pointer over the ranges replaces the old per-row overlap scan
 *  (O(rows × letters) → O(rows + letters)). Exported for unit tests. */
export function assignFlatRowLetters(
  rows: ReadonlyArray<{ start: number; end: number }>,
  ranges: ReadonlyArray<LetterRange>,
): string[][] {
  const out: string[][] = [];
  // `base` only advances: once a range ends at or before a row's start it can
  // never overlap a later (higher) row, so it's skipped for good.
  let base = 0;
  for (const row of rows) {
    while (base < ranges.length && ranges[base]!.end <= row.start) base++;
    const letters: string[] = [];
    for (let j = base, r = ranges[j]; r && r.start < row.end; r = ranges[++j]) {
      if (r.end > row.start) letters.push(r.letter);
    }
    out.push(letters);
  }
  return out;
}

/** Every letter the items in `[first, last]` cover, in screen order. */
export function lettersInRange(
  items: readonly GalleryItem[],
  first: number,
  last: number,
): Set<string> {
  const set = new Set<string>();
  for (let i = first; i <= last; i++) {
    const it = items[i];
    if (!it) continue;
    if (it.kind === "letter-header") set.add(it.letter);
    else if (it.kind === "row") for (const l of it.letters) set.add(l);
    else if (it.kind === "list-row") set.add(it.letter);
  }
  return set;
}

export function itemIndexAtPosition(
  items: readonly GalleryItem[],
  position: number,
): number {
  return items.findIndex(
    (it) =>
      (it.kind === "row" &&
        position >= it.startPosition &&
        position < it.endPosition) ||
      (it.kind === "list-row" && it.position === position),
  );
}

/** A letter picked in the jump menu, and whether it has reached the screen. */
export interface LetterPick {
  letter: string;
  shown: boolean;
}

/** Drops a pick once its letter has been on screen and scrolled away. */
export function settleLetterPick(
  pick: LetterPick | null,
  visible: ReadonlySet<string>,
): LetterPick | null {
  if (!pick) return null;
  if (visible.has(pick.letter))
    return pick.shown ? pick : { ...pick, shown: true };
  return pick.shown ? null : pick;
}

/** The picked letter while it is on screen, because a jump often lands on a
 *  row that starts with the letter before it. */
export function currentLetterIn(
  visible: ReadonlySet<string>,
  pick: LetterPick | null,
): string {
  if (pick && visible.has(pick.letter)) return pick.letter;
  return visible.values().next().value ?? "";
}

export function useGalleryVirtualItems(opts: Options) {
  const skeletonRows = opts.skeletonRowCount ?? 4;

  const letterRanges = computed<LetterRange[]>(() =>
    buildLetterRanges(
      opts.charIndex.value,
      opts.total.value,
      opts.sections?.value ?? false,
    ),
  );

  const cardHeightPx = () =>
    opts.cardHeight != null
      ? toValue(opts.cardHeight)
      : Math.round(REFERENCE_COVER_WIDTH_PX / DEFAULT_COVER_RATIO);

  // Uniform row height (cards share one fixed art height) keeps the scroller
  // exact-offset regardless of how many variable-width cards a row holds.
  const rowHeightPx = computed(() => cardHeightPx() + ROW_CHROME_PX);

  const fallbackRatio = () => {
    const r = opts.fallbackRatio != null ? toValue(opts.fallbackRatio) : 0;
    return r > 0 ? r : DEFAULT_COVER_RATIO;
  };

  /** Per-build ratio lookup. Resolves the fallback once so the packer's
   *  hot path (one call per position) stays a single map read. */
  const makeRatioAt = () => {
    const fallback = fallbackRatio();
    return (position: number): number => {
      const r = opts.ratioAt?.(position);
      return r != null && r > 0 ? r : fallback;
    };
  };

  // `unknown` matches RVirtualScroller's generic prop. Row / skeleton-row
  // share the uniform height; every other kind is fixed.
  function getItemHeight(item: unknown): number {
    const entry = item as GalleryItem;
    const { kind } = entry;
    if (kind === "row" || kind === "skeleton-row") return rowHeightPx.value;
    if (kind !== "list-row") return FIXED_HEIGHT_BY_KIND[kind] ?? 0;
    return listRowHeight(opts.listSettledDetail?.(entry.position) ?? 0);
  }

  // ── Structural sharing across re-packs ────────────────────────────────
  // A measured cover ratio change bumps `ratioVersion`, re-running the build.
  // Only the run of rows from the first re-measured cover onward actually
  // reflows; everything before stays identical. So we REUSE the previous
  // build's item objects whenever their content matches (looked up by stable
  // key). A reused object keeps its reference, so (paired with the scroller's
  // content-derived `get-item-key`) Vue moves the untouched rows instead of
  // re-rendering them, and only the reflowed rows allocate. This turns a
  // per-bump O(total) re-allocation into O(reflowed rows). `prevByKey` holds
  // the last build and survives across evaluations as closure state; if it
  // ever goes stale the only cost is a missed reuse (emitted items are always
  // correct, since they're built fresh from the current pack every time).
  let prevByKey = new Map<string, GalleryItem>();

  function sameLetters(a: readonly string[], b: readonly string[]): boolean {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
  }
  function shareRow(
    start: number,
    end: number,
    letters: string[],
  ): GalleryItem {
    const prev = prevByKey.get(`row-${start}`);
    if (
      prev?.kind === "row" &&
      prev.endPosition === end &&
      sameLetters(prev.letters, letters)
    ) {
      return prev;
    }
    return {
      kind: "row",
      key: `row-${start}`,
      startPosition: start,
      endPosition: end,
      letters,
    };
  }
  function shareHeader(letter: string): GalleryItem {
    // A header's whole content is its letter, which the key encodes. Same key
    // ⇒ identical, always reusable.
    const prev = prevByKey.get(`lh-${letter}`);
    if (prev?.kind === "letter-header") return prev;
    return { kind: "letter-header", key: `lh-${letter}`, letter };
  }
  function shareListRow(position: number, letter: string): GalleryItem {
    const prev = prevByKey.get(`lr-${position}`);
    if (prev?.kind === "list-row" && prev.letter === letter) return prev;
    return { kind: "list-row", key: `lr-${position}`, position, letter };
  }

  // Build the structural body for the current state. Reads every layout dep
  // (so the wrapping computed tracks them) and routes row / header / list-row
  // emission through the share helpers above. Split out from the cache refresh
  // so every early-returning branch still flows through one place.
  function buildItems(): GalleryItem[] {
    const items: GalleryItem[] = [];

    if (opts.notFound?.value) {
      items.push({
        kind: "empty",
        key: "not-found",
        message: opts.notFoundMessage?.value ?? opts.emptyMessage.value,
      });
      return items;
    }

    // List layout: one virtual item per ROM position. The view template
    // resolves each row via `getRomAt(position)` and renders skeleton vs real
    // inside the same kind. Group-by-letter in list mode is deferred
    // (list-mode MVP first).
    if (opts.layout.value === "list") {
      if (opts.loadingInitial.value && opts.total.value === 0) {
        // Bootstrap phase: placeholder rows give the scroller a shape while
        // metadata is in flight. Enough to fill a typical viewport.
        const skeletonListRows = Math.max(skeletonRows * 4, 12);
        for (let i = 0; i < skeletonListRows; i++) {
          items.push({
            kind: "skeleton-list-row",
            key: `sk-list-${i}`,
            index: i,
          });
        }
        return items;
      }
      if (opts.total.value === 0) {
        items.push({
          kind: "empty",
          key: "empty",
          message: opts.emptyMessage.value,
        });
        return items;
      }
      const ranges = letterRanges.value;
      const total = opts.total.value;
      // Walk `ranges` once (sorted by start) to tag each position with its
      // letter (drives the jump strip's scroll-spy).
      let rangeIdx = 0;
      for (let p = 0; p < total; p++) {
        while (
          rangeIdx + 1 < ranges.length &&
          p >= ranges[rangeIdx + 1]!.start
        ) {
          rangeIdx++;
        }
        items.push(shareListRow(p, ranges[rangeIdx]?.letter ?? "#"));
      }
      return items;
    }

    // Grid + first-window-loading: skeleton rows until the server returns
    // `total` and `charIndex`.
    if (opts.loadingInitial.value && opts.total.value === 0) {
      const columns = Math.max(1, opts.columns.value);
      let cards = skeletonRows * columns;
      for (let i = 0; cards > 0; i++) {
        const rowCards = Math.min(columns, cards);
        items.push({
          kind: "skeleton-row",
          key: `skel-${i}`,
          index: i,
          cards: rowCards,
        });
        cards -= rowCards;
      }
      if (items.length > 0) return items;
    }

    if (opts.total.value === 0) {
      items.push({
        kind: "empty",
        key: "empty",
        message: opts.emptyMessage.value,
      });
      return items;
    }

    const total = opts.total.value;
    const ranges = letterRanges.value;
    const cardHeight = cardHeightPx();
    const gap = opts.gap != null ? toValue(opts.gap) : 12;
    // At least one card wide before the container is measured.
    const rowWidth = Math.max(
      cardHeight,
      opts.rowWidth != null ? toValue(opts.rowWidth) : 0,
    );
    // Track the version so a measured-ratio change re-runs the pack.
    void (opts.ratioVersion ? opts.ratioVersion.value : 0);
    const ratioAt = makeRatioAt();

    // A sort without groups gets no server char index, so grouping would have
    // no headers to build and would render nothing.
    if (opts.groupBy.value === "letter" && ranges.length > 0) {
      // Each group gets a header and its own flow-packed rows.
      for (const range of ranges) {
        items.push(shareHeader(range.letter));
        for (const row of packFlowRows(
          range.start,
          range.end,
          rowWidth,
          cardHeight,
          gap,
          ratioAt,
        )) {
          items.push(shareRow(row.start, row.end, [range.letter]));
        }
      }
    } else {
      // Flat: flow-pack the whole list, then tag every row with its
      // overlapping letters in one linear pass (not a per-row scan).
      const rows = packFlowRows(0, total, rowWidth, cardHeight, gap, ratioAt);
      const lettersPerRow = assignFlatRowLetters(rows, ranges);
      for (const [i, row] of rows.entries()) {
        items.push(shareRow(row.start, row.end, lettersPerRow[i]!));
      }
    }

    return items;
  }

  const virtualItems = computed<GalleryItem[]>(() => {
    const items = buildItems();
    // Refresh the reuse cache from this build for the next re-pack. Cheap
    // O(items) bookkeeping; the win is the avoided re-allocation in buildItems.
    const nextByKey = new Map<string, GalleryItem>();
    for (const it of items) nextByKey.set(it.key, it);
    prevByKey = nextByKey;
    return items;
  });

  // Available letters: every letter in the server's charIndex,
  // independent of which windows are currently loaded.
  const availableLetters = computed<Set<string>>(() => {
    const set = new Set<string>();
    for (const r of letterRanges.value) set.add(r.letter);
    return set;
  });

  // Every group in gallery order, for a jump menu of section labels.
  const groupOrder = computed<string[]>(() =>
    letterRanges.value.map((r) => r.letter),
  );
  // The same groups with the positions they span, for the section scrubber.
  const groupRanges = computed<readonly LetterRange[]>(
    () => letterRanges.value,
  );

  // letter → index in virtualItems for scroll-to-letter.
  const letterToIndex = computed<Map<string, number>>(() => {
    const map = new Map<string, number>();
    const items = virtualItems.value;

    // List layout: one virtual item per position. Walk once and pin
    // each letter to its first list-row index. Bootstrap phase paints
    // skeleton-list-rows that aren't tied to a letter, so the map is
    // empty until `total` resolves, same pattern as grid.
    if (opts.layout.value === "list") {
      for (const [i, it] of items.entries()) {
        if (it.kind === "list-row" && !map.has(it.letter)) {
          map.set(it.letter, i);
        }
      }
      return map;
    }

    // Pass 1, grouped mode: letter-header anchors are exact.
    for (const [i, it] of items.entries()) {
      if (it.kind === "letter-header" && !map.has(it.letter)) {
        map.set(it.letter, i);
      }
    }

    if (opts.groupBy.value !== "letter") {
      // Map each letter to the variable-size row containing its first
      // position. Both rows and ranges are ascending → one forward walk.
      const ranges = letterRanges.value; // sorted by start
      let li = 0;
      for (let i = 0; i < items.length && li < ranges.length; i++) {
        const it = items[i]!;
        if (it.kind !== "row") continue;
        for (
          let r = ranges[li];
          r && r.start >= it.startPosition && r.start < it.endPosition;
          r = ranges[++li]
        ) {
          if (!map.has(r.letter)) map.set(r.letter, i);
        }
      }
    }

    return map;
  });

  return {
    virtualItems,
    letterToIndex,
    availableLetters,
    groupOrder,
    groupRanges,
    getItemHeight,
    ALPHABET,
  };
}
