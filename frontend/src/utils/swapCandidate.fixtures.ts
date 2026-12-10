import type { SwapCandidate } from "@/services/api/streaming";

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
