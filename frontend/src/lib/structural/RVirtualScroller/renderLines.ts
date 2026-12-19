import { segmentAt } from "./sectionLayout";
import type {
  ItemKey,
  LineRange,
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
    line: l,
    top: geometry.lineTop(l) - origin,
    size: geometry.lineSize(l),
    cells,
  };
}

export function mountedLines(
  range: LineRange,
  kept: readonly number[],
  lineCount: number,
): number[] {
  const lines: number[] = [];
  for (let l = range.first; l <= range.last; l++) lines.push(l);
  const extra = kept.filter(
    (l) => l >= 0 && l < lineCount && (l < range.first || l > range.last),
  );
  if (!extra.length) return lines;
  return [...new Set([...lines, ...extra])].sort((a, b) => a - b);
}

/** The mounted lines of a list without sections. */
export function buildFlatLines(
  source: RenderSource,
  lines: readonly number[],
): RenderedLine[] {
  return lines.map((l) => buildLine(source, l, 0));
}

function buildGroup(
  source: RenderSource,
  s: number,
  body: readonly number[],
): RenderedGroup {
  const { geometry } = source;
  const segment = geometry.sectionLayout.value!.segments[s]!;
  const top = geometry.lineTop(segment.firstLine);
  return {
    key: `section-${s}`,
    top,
    size: geometry.lineEnd(segment.lastLine) - top,
    head: segment.headed ? buildLine(source, segment.firstLine, top) : null,
    lines: body.map((l) => buildLine(source, l, top)),
  };
}

/** The mounted lines of a list with sections: one box per section holding any
 *  of `lines`, each with its header always mounted so it can pin however far
 *  its body has scrolled. */
export function buildSectionGroups(
  source: RenderSource,
  lines: readonly number[],
): RenderedGroup[] {
  const layout = source.geometry.sectionLayout.value;
  if (!layout) return [];
  const bodies = new Map<number, number[]>();
  for (const l of lines) {
    const s = layout.segmentOfLine[l]!;
    const body = bodies.get(s) ?? [];
    const segment = layout.segments[s]!;
    if (!(segment.headed && l === segment.firstLine)) body.push(l);
    bodies.set(s, body);
  }
  return [...bodies].map(([s, body]) => buildGroup(source, s, body));
}

/** The segment of the line holding an item, for jumps. */
export function segmentOfItem(geometry: LineGeometry, index: number) {
  const layout = geometry.sectionLayout.value;
  return layout ? segmentAt(layout, geometry.lineOfItem(index)) : null;
}
