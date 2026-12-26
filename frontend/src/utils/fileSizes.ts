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

/** Convert bytes to `unit`, dropping the digits `toBytes` rounding adds. */
export function fromBytes(bytes: number, unit: SizeUnit): number {
  return Number((bytes / UNIT_BYTES[unit]).toFixed(4));
}

/** The largest unit that shows `bytes` as at least 1, or MB without a size. */
export function unitForBytes(bytes: number | null): SizeUnit {
  if (bytes === null) return "MB";
  return SIZE_UNITS.findLast((unit) => bytes >= UNIT_BYTES[unit]) ?? "KB";
}
