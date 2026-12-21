import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AppDataUsageSchema } from "@/__generated__";
import storeAuth from "@/stores/auth";
import { userFixture } from "@/utils/user.fixtures";
import AppDataSection from "./AppDataSection.vue";

const { fetchAppData, deleteAppData, confirm, snackbarError } = vi.hoisted(
  () => ({
    fetchAppData: vi.fn(),
    deleteAppData: vi.fn(),
    confirm: vi.fn(),
    snackbarError: vi.fn(),
  }),
);

vi.mock("@/services/api/app-data", () => ({
  default: { fetchAppData, deleteAppData },
}));
vi.mock("vue-i18n");
vi.mock("@/composables/useConfirm", () => ({ useConfirm: () => confirm }));
vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: snackbarError }),
}));

function usage(keys: string[]): { data: AppDataUsageSchema } {
  return {
    data: {
      entries: keys.map((key) => ({
        namespace: "argosy",
        key,
        size_bytes: 320,
        content_hash: "abc",
        updated_at: "2026-12-01T00:00:00+00:00",
      })),
      used_bytes: 320 * keys.length,
      max_bytes: 16 * 1024 * 1024,
      max_value_bytes: 1024 * 1024,
    },
  };
}

function deleteButtons(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAll('button[aria-label="common.delete"]');
}

beforeEach(() => {
  storeAuth().user = userFixture({ oauth_scopes: ["me.read", "me.write"] });
});

describe("AppDataSection", () => {
  it("lists the stored values", async () => {
    fetchAppData.mockResolvedValue(usage(["movable.sed", "config.json"]));
    const wrapper = mount(AppDataSection);
    await flushPromises();

    expect(wrapper.text()).toContain("argosy / movable.sed");
    expect(wrapper.text()).toContain("argosy / config.json");
    expect(deleteButtons(wrapper)).toHaveLength(2);
  });

  it("deletes a value after confirming and reloads", async () => {
    fetchAppData
      .mockResolvedValueOnce(usage(["movable.sed"]))
      .mockResolvedValueOnce(usage([]));
    deleteAppData.mockResolvedValue({});
    confirm.mockResolvedValue(true);
    const wrapper = mount(AppDataSection);
    await flushPromises();

    await deleteButtons(wrapper)[0]!.trigger("click");
    await flushPromises();

    expect(deleteAppData).toHaveBeenCalledWith("argosy", "movable.sed");
    expect(fetchAppData).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain("settings.app-data-empty");
  });

  it("keeps the value when the confirm is declined", async () => {
    fetchAppData.mockResolvedValue(usage(["movable.sed"]));
    confirm.mockResolvedValue(false);
    const wrapper = mount(AppDataSection);
    await flushPromises();

    await deleteButtons(wrapper)[0]!.trigger("click");
    await flushPromises();

    expect(deleteAppData).not.toHaveBeenCalled();
  });

  it("reports a failed delete", async () => {
    fetchAppData.mockResolvedValue(usage(["movable.sed"]));
    deleteAppData.mockRejectedValue(new Error("boom"));
    confirm.mockResolvedValue(true);
    const wrapper = mount(AppDataSection);
    await flushPromises();

    await deleteButtons(wrapper)[0]!.trigger("click");
    await flushPromises();

    expect(snackbarError).toHaveBeenCalled();
    expect(wrapper.text()).toContain("argosy / movable.sed");
  });

  it("hides delete without the me.write scope", async () => {
    storeAuth().user = userFixture({ oauth_scopes: ["me.read"] });
    fetchAppData.mockResolvedValue(usage(["movable.sed"]));
    const wrapper = mount(AppDataSection);
    await flushPromises();

    expect(deleteButtons(wrapper)).toHaveLength(0);
  });

  it("retries after a load error", async () => {
    fetchAppData
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValueOnce(usage(["movable.sed"]));
    const wrapper = mount(AppDataSection);
    await flushPromises();

    expect(wrapper.text()).toContain("settings.app-data-load-failed");
    await wrapper.get("button").trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("argosy / movable.sed");
  });
});
