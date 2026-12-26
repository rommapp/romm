const FIRST_DECADE = 1960;

/** Parse a four-digit year, the shape the `/roms` release year bounds accept. */
export function parseYear(raw: string): number | null {
  return /^[1-9]\d{3}$/.test(raw) ? Number(raw) : null;
}

/** First year of each decade, newest first. */
export function listDecades(currentYear = new Date().getFullYear()): number[] {
  const decades: number[] = [];
  for (let d = currentYear - (currentYear % 10); d >= FIRST_DECADE; d -= 10) {
    decades.push(d);
  }
  return decades;
}

export function decadeEnd(decade: number): number {
  return decade + 9;
}

/** The decade a range covers exactly, or null for any other range. */
export function decadeOfRange(
  min: number | null,
  max: number | null,
): number | null {
  return min !== null && min % 10 === 0 && max === decadeEnd(min) ? min : null;
}
