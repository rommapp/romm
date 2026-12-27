import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AppDataUsageSchema } from "@/__generated__";
import storeAuth from "@/app/stores/auth";
import storePlatforms from "@/app/stores/platforms";
import { platformFixture } from "@/app/utils/platform.fixtures";
import { userFixture } from "@/app/utils/user.fixtures";
import AppDataSection from "./AppDataSection.vue";

const {
  fetchAppData,
  fetchAppDataValue,
  putAppData,
  deleteAppData,
  confirm,
  snackbarError,
} = vi.hoisted(() => ({
  fetchAppData: vi.fn(),
  fetchAppDataValue: vi.fn(),
  putAppData: vi.fn(),
  deleteAppData: vi.fn(),
  confirm: vi.fn(),
  snackbarError: vi.fn(),
}));

vi.mock("@/app/services/api/appdata", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/app/services/api/appdata")>()),
  default: { fetchAppData, fetchAppDataValue, putAppData, deleteAppData },
}));
vi.mock("vue-i18n");
vi.mock("@/app/composables/useConfirm", () => ({ useConfirm: () => confirm }));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: snackbarError }),
}));

function usage(
  keys: string[],
  namespace = "argosy",
): { data: AppDataUsageSchema } {
  return {
    data: {
      entries: keys.map((key) => ({
        namespace,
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

function replaceButtons(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAll('button[aria-label="settings.appdata-replace"]');
}

beforeEach(() => {
  storeAuth().user = userFixture({ oauth_scopes: ["me.read", "me.write"] });
  const platforms = storePlatforms();
  platforms.fetchPlatforms = vi.fn().mockResolvedValue([]);
  platforms.allPlatforms = [
    platformFixture({ id: 1, slug: "3ds", display_name: "Nintendo 3DS" }),
  ];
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
    expect(wrapper.text()).toContain("settings.appdata-empty");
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

  it("hides delete and replace without the me.write scope", async () => {
    storeAuth().user = userFixture({ oauth_scopes: ["me.read"] });
    fetchAppData.mockResolvedValue(usage(["movable.sed"]));
    const wrapper = mount(AppDataSection);
    await flushPromises();

    expect(deleteButtons(wrapper)).toHaveLength(0);
    expect(replaceButtons(wrapper)).toHaveLength(0);
    expect(wrapper.find('button[aria-label="common.download"]').exists()).toBe(
      true,
    );
  });

  it("lists console identities under their platform name", async () => {
    fetchAppData.mockResolvedValue(usage(["3ds"], "identity"));
    const wrapper = mount(AppDataSection);
    await flushPromises();

    const identities = wrapper.get('[data-testid="appdata-identities"]');
    expect(identities.text()).toContain("Nintendo 3DS");
    expect(wrapper.get('[data-testid="appdata-others"]').text()).toContain(
      "settings.appdata-empty",
    );
  });

  it("replaces a value with the picked file and reloads", async () => {
    fetchAppData.mockResolvedValue(usage(["movable.sed"]));
    putAppData.mockResolvedValue({});
    const wrapper = mount(AppDataSection);
    await flushPromises();

    await replaceButtons(wrapper)[0]!.trigger("click");
    const input = wrapper.get<HTMLInputElement>('input[type="file"]');
    const file = new File(["NEW"], "movable.sed");
    Object.defineProperty(input.element, "files", { value: [file] });
    await input.trigger("change");
    await flushPromises();

    expect(putAppData).toHaveBeenCalledWith("argosy", "movable.sed", file);
    expect(fetchAppData).toHaveBeenCalledTimes(2);
  });

  it("refuses a replacement over the value limit", async () => {
    fetchAppData.mockResolvedValue(usage(["movable.sed"]));
    const wrapper = mount(AppDataSection);
    await flushPromises();

    await replaceButtons(wrapper)[0]!.trigger("click");
    const input = wrapper.get<HTMLInputElement>('input[type="file"]');
    const file = new File([new Uint8Array(1024 * 1024 + 1)], "big.bin");
    Object.defineProperty(input.element, "files", { value: [file] });
    await input.trigger("change");
    await flushPromises();

    expect(putAppData).not.toHaveBeenCalled();
    expect(snackbarError).toHaveBeenCalled();
  });

  it("downloads a value under its key", async () => {
    fetchAppData.mockResolvedValue(usage(["movable.sed"]));
    fetchAppDataValue.mockResolvedValue({ data: new Blob(["ONE"]) });
    const createUrl = vi.fn(() => "blob:x");
    const revokeUrl = vi.fn();
    // jsdom has no object URLs.
    Object.assign(URL, {
      createObjectURL: createUrl,
      revokeObjectURL: revokeUrl,
    });
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});
    const wrapper = mount(AppDataSection);
    await flushPromises();

    await wrapper.get('button[aria-label="common.download"]').trigger("click");
    await flushPromises();

    expect(fetchAppDataValue).toHaveBeenCalledWith("argosy", "movable.sed");
    expect(click).toHaveBeenCalled();
    expect(revokeUrl).toHaveBeenCalledWith("blob:x");
  });

  it("retries after a load error", async () => {
    fetchAppData
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValueOnce(usage(["movable.sed"]));
    const wrapper = mount(AppDataSection);
    await flushPromises();

    expect(wrapper.text()).toContain("settings.appdata-load-failed");
    await wrapper.get(".r-appdata__error button").trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("argosy / movable.sed");
  });
});
