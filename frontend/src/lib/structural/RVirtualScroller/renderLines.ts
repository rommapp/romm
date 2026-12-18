import { segmentAt } from "./sectionLayout";
import type {
  ItemKey,
  ItemRange,
  RenderedCell,
  RenderedGroup,
  RenderedLine,
} from "./types";
import type { LineGeometry } from "./useLineGeometry";

export interface RenderSource {
  geometry: LineGeometry;
  items: readonly unknown[];
  getItemKey: ((item: unknown, index: number) => ItemKey) | undefined;
}

/** Line `l` with its cells, positioned relative to `origin`. */
function buildLine(
  { geometry, items, getItemKey }: RenderSource,
  l: number,
  origin: number,
): RenderedLine {
  const cells: RenderedCell[] = [];
  const end = geometry.lineFirstItem(l + 1);
  for (let i = geometry.lineFirstItem(l); i < end; i++) {
    cells.push({
      item: items[i],
      index: i,
      key: getItemKey ? getItemKey(items[i], i) : i,
    });
  }
  return {
    key: cells[0]!.key,
    top: geometry.lineTop(l) - origin,
    size: geometry.lineSize(l),
    cells,
  };
}

/** The mounted lines of a list without sections. */
export function buildFlatLines(
  source: RenderSource,
  lines: ItemRange,
): RenderedLine[] {
  const out: RenderedLine[] = [];
  for (let l = lines.first; l <= lines.last; l++) {
    out.push(buildLine(source, l, 0));
  }
  return out;
}

/** The mounted lines of a list with sections: one box per section touching
 *  `lines`, each with its header always mounted so it can pin however far its
 *  body has scrolled. */
export function buildSectionGroups(
  source: RenderSource,
  lines: ItemRange,
): RenderedGroup[] {
  const { geometry } = source;
  const layout = geometry.sectionLayout.value;
  if (!layout) return [];
  const out: RenderedGroup[] = [];
  const firstSegment = layout.segmentOfLine[lines.first]!;
  const lastSegment = layout.segmentOfLine[lines.last]!;
  for (let s = firstSegment; s <= lastSegment; s++) {
    const segment = layout.segments[s]!;
    const top = geometry.lineTop(segment.firstLine);
    const bodyFirst = segment.firstLine + (segment.headed ? 1 : 0);
    const body: RenderedLine[] = [];
    const to = Math.min(lines.last, segment.lastLine);
    for (let l = Math.max(lines.first, bodyFirst); l <= to; l++) {
      body.push(buildLine(source, l, top));
    }
    out.push({
      key: `section-${s}`,
      top,
      size: geometry.lineEnd(segment.lastLine) - top,
      head: segment.headed ? buildLine(source, segment.firstLine, top) : null,
      lines: body,
    });
  }
  return out;
}

/** The segment of the line holding an item, for jumps. */
export function segmentOfItem(geometry: LineGeometry, index: number) {
  const layout = geometry.sectionLayout.value;
  return layout ? segmentAt(layout, geometry.lineOfItem(index)) : null;
}
