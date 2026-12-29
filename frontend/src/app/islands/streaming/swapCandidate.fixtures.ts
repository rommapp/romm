import type { SwapCandidate } from "@/app/islands/streaming/api";

export function swapCandidateFixture(
  id: number,
  overrides: Partial<SwapCandidate> = {},
): SwapCandidate {
  return {
    rom_id: id,
    name: `Game ${id}`,
    platform: "snes",
    swappable: true,
    reason: null,
    ...overrides,
  };
}
