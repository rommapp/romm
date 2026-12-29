export interface Bounds {
  first: number;
  last: number;
}

export const EMPTY_BOUNDS: Readonly<Bounds> = { first: 0, last: -1 };

export type ItemKey = string | number;

export interface OffsetShift {
  fromIndex: number;
  px: number;
}

export interface Cell<T> {
  item: T;
  index: number;
  key: ItemKey;
}

export interface RenderedTrack<T> {
  key: ItemKey;
  startPx: number;
  cells: Cell<T>[];
}
