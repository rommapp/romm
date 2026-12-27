import { beforeEach, describe, expect, it, vi } from "vitest";
import { useAuditLog } from "@/app/composables/useAuditLog";
import auditApi from "@/app/services/api/audit";
import { makeAuditEvent } from "@/app/utils/auditEvents.fixtures";

vi.mock("@/app/services/api/audit", () => ({
  default: { getAuditEvents: vi.fn() },
}));

const getAuditEvents = vi.mocked(auditApi.getAuditEvents);

function page(ids: number[], total: number, maxId: number | null = null) {
  return {
    data: {
      items: ids.map((id) => makeAuditEvent({ id })),
      total,
      limit: 2,
      offset: 0,
      max_id: maxId,
    },
  } as Awaited<ReturnType<typeof auditApi.getAuditEvents>>;
}

beforeEach(() => {
  getAuditEvents.mockReset();
});

describe("useAuditLog", () => {
  it("pins later pages to the highest id the first one saw", async () => {
    getAuditEvents
      .mockResolvedValueOnce(page([9, 8], 3, 12))
      .mockResolvedValueOnce(page([7], 3));
    const log = useAuditLog(2);

    await log.reset({ categories: ["consumption"] });
    await log.loadMore();

    expect(getAuditEvents).toHaveBeenLastCalledWith({
      categories: ["consumption"],
      maxId: 12,
      limit: 2,
      offset: 2,
    });
    expect(log.events.value.map((e) => e.id)).toEqual([9, 8, 7]);
    expect(log.hasMore.value).toBe(false);
  });

  it("clears what the old filters matched when a reload fails", async () => {
    getAuditEvents
      .mockResolvedValueOnce(page([9, 8], 2))
      .mockRejectedValueOnce(new Error("down"));
    const log = useAuditLog(2);

    await log.reset({});
    await expect(log.reset({ search: "new" })).rejects.toThrow("down");

    expect(log.events.value).toEqual([]);
    expect(log.hasMore.value).toBe(false);
  });

  it("drops a page that a newer reset overtook", async () => {
    let resolveFirst: (value: ReturnType<typeof page>) => void = () => {};
    getAuditEvents
      .mockReturnValueOnce(new Promise((resolve) => (resolveFirst = resolve)))
      .mockResolvedValueOnce(page([5], 1));
    const log = useAuditLog(2);

    const stale = log.reset({ search: "old" });
    await log.reset({ search: "new" });
    resolveFirst(page([1, 2], 2));
    await stale;

    expect(log.events.value.map((e) => e.id)).toEqual([5]);
    expect(log.loading.value).toBe(false);
  });
});
