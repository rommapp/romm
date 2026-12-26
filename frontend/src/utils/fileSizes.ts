const UNIT_BYTES = {
  KB: 1024,
  MB: 1024 ** 2,
  GB: 1024 ** 3,
} as const;

export type SizeUnit = keyof typeof UNIT_BYTES;

export const SIZE_UNITS: readonly SizeUnit[] = ["KB", "MB", "GB"];

export function toBytes(value: number, unit: SizeUnit): number {
  return Math.round(value * UNIT_BYTES[unit]);
}

/** The shortest number in `unit` that `toBytes` turns back into `bytes`. */
export function fromBytes(bytes: number, unit: SizeUnit): number {
  const exact = bytes / UNIT_BYTES[unit];
  // Ten decimals tell single bytes apart in the largest unit.
  for (let decimals = 0; decimals < 10; decimals += 1) {
    const rounded = Number(exact.toFixed(decimals));
    if (toBytes(rounded, unit) === bytes) return rounded;
  }
  return exact;
}

/** The largest unit that shows `bytes` as at least 1, or MB when there is no size. */
export function unitForBytes(bytes: number | null): SizeUnit {
  if (bytes === null) return "MB";
  return SIZE_UNITS.findLast((unit) => bytes >= UNIT_BYTES[unit]) ?? "KB";
}
