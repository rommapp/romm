// useBoxFaces: resolves the three flat scans an interactive 3D box needs
// (front / back / spine) for a rom, and reports whether the full set is
// available.
//
//   * front  - the `box2d` slot, falling back to the rom's own cover chain.
//              The stored front comes from the same scan set as the back
//              and spine, so preferring it keeps the three faces visually
//              consistent even when another provider won the cover.
//   * back   - the `box2d_back` slot
//   * spine  - the `box2d_side` slot
//
// Each slot's URL comes resolved in `media_urls`: a media folder file, or
// otherwise the first provider's. A provider face is stored only when the
// user enabled its media type in `scan.media`, so without uploads `complete`
// is false for most libraries until they opt in and re-scan.
// RBox3D is only mounted when `complete` is true; otherwise the surface
// keeps the flat cover.
import {
  computed,
  toValue,
  type ComputedRef,
  type MaybeRefOrGetter,
} from "vue";
import type { SimpleRom } from "@/app/stores/roms";

/** The face-relevant slice of a rom: satisfied by both `SimpleRom` and
 *  `DetailedRom`. */
export type BoxFacesRom = Pick<
  SimpleRom,
  "media_urls" | "path_cover_large" | "path_cover_small"
>;

export interface BoxFaces {
  front: string | null;
  back: string | null;
  spine: string | null;
  /** All three faces resolved → the rom can render as a real 3D box. */
  complete: boolean;
}

/** Pure resolution core: no Vue, exported for unit tests. */
export function computeBoxFaces(rom: BoxFacesRom): BoxFaces {
  const front =
    rom.media_urls.box2d ??
    rom.path_cover_large ??
    rom.path_cover_small ??
    null;
  const back = rom.media_urls.box2d_back ?? null;
  const spine = rom.media_urls.box2d_side ?? null;

  return {
    front,
    back,
    spine,
    complete: Boolean(front && back && spine),
  };
}

export function useBoxFaces(
  rom: MaybeRefOrGetter<BoxFacesRom | null | undefined>,
): ComputedRef<BoxFaces> {
  return computed(() => {
    const r = toValue(rom);
    if (!r) return { front: null, back: null, spine: null, complete: false };
    return computeBoxFaces(r);
  });
}
