import { flushPromises, mount } from "@vue/test-utils";
import { AxiosError } from "axios";
import { beforeEach, describe, expect, it, vi } from "vitest";
import storeAuth from "@/app/stores/auth";
import { responseError } from "@/app/test-utils/serverError";
import { userFixture } from "@/app/utils/user.fixtures";
import RetroAchievementsSection from "./RetroAchievementsSection.vue";

const {
  fetchCurrentUser,
  linkRetroAchievements,
  unlinkRetroAchievements,
  refreshRetroAchievements,
  confirm,
  snackbarError,
  snackbarSuccess,
  socketHandlers,
} = vi.hoisted(() => ({
  fetchCurrentUser: vi.fn(),
  linkRetroAchievements: vi.fn(),
  unlinkRetroAchievements: vi.fn(),
  refreshRetroAchievements: vi.fn(),
  confirm: vi.fn(),
  snackbarError: vi.fn(),
  snackbarSuccess: vi.fn(),
  socketHandlers: new Map<string, (payload: unknown) => void>(),
}));

vi.mock("@/app/services/api/user", () => ({
  default: {
    fetchCurrentUser,
    linkRetroAchievements,
    unlinkRetroAchievements,
    refreshRetroAchievements,
  },
}));

vi.mock("vue-i18n");

vi.mock("@/app/composables/useConfirm", () => ({ useConfirm: () => confirm }));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: snackbarSuccess, error: snackbarError }),
}));
vi.mock("@/app/composables/useSocketEvent", () => ({
  useSocketEvent: (event: string, handler: (payload: unknown) => void) => {
    socketHandlers.set(event, handler);
    return { stop: vi.fn() };
  },
}));

function httpError(status: number | null): AxiosError {
  return status === null ? new AxiosError("failed") : responseError(status, {});
}

function buttons(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAll("button");
}

async function fillAndLink(wrapper: ReturnType<typeof mount>) {
  const inputs = wrapper.findAll("input");
  await inputs[0]!.setValue("raUser");
  await inputs[1]!.setValue("hunter2");
  await buttons(wrapper)[0]!.trigger("click");
  await flushPromises();
}

beforeEach(() => {
  socketHandlers.clear();
  for (const fn of [
    fetchCurrentUser,
    linkRetroAchievements,
    unlinkRetroAchievements,
    refreshRetroAchievements,
    confirm,
    snackbarError,
    snackbarSuccess,
  ]) {
    fn.mockReset();
  }
  fetchCurrentUser.mockResolvedValue({ data: { id: 1 } });
  storeAuth().user = userFixture({
    id: 1,
    ra_username: null,
    ra_login_stored: false,
  });
});

describe("RetroAchievementsSection link form", () => {
  it("shows no token note", () => {
    const wrapper = mount(RetroAchievementsSection);

    expect(wrapper.find(".r-ra__note").exists()).toBe(false);
  });

  it("disables Link until username and password are filled", async () => {
    const wrapper = mount(RetroAchievementsSection);
    expect(buttons(wrapper)[0]!.attributes("disabled")).toBeDefined();

    await wrapper.findAll("input")[0]!.setValue("raUser");
    expect(buttons(wrapper)[0]!.attributes("disabled")).toBeDefined();

    await wrapper.findAll("input")[1]!.setValue("hunter2");
    expect(buttons(wrapper)[0]!.attributes("disabled")).toBeUndefined();
  });

  it("links, reloads the user and clears the password", async () => {
    linkRetroAchievements.mockResolvedValue({ data: {} });
    const wrapper = mount(RetroAchievementsSection);

    await fillAndLink(wrapper);

    expect(linkRetroAchievements).toHaveBeenCalledWith({
      id: 1,
      username: "raUser",
      password: "hunter2",
    });
    expect(fetchCurrentUser).toHaveBeenCalledTimes(1);
    expect(snackbarSuccess).toHaveBeenCalled();
    expect(
      (wrapper.findAll("input")[1]!.element as HTMLInputElement).value,
    ).toBe("");
  });

  it("starts a full sync after a successful link", async () => {
    linkRetroAchievements.mockResolvedValue({ data: {} });
    refreshRetroAchievements.mockResolvedValue({});
    const wrapper = mount(RetroAchievementsSection);

    await fillAndLink(wrapper);

    expect(refreshRetroAchievements).toHaveBeenCalledWith({
      id: 1,
      incremental: false,
    });
  });

  it("keeps the link done when the follow-up sync fails", async () => {
    linkRetroAchievements.mockResolvedValue({ data: {} });
    refreshRetroAchievements.mockRejectedValue(httpError(500));
    const wrapper = mount(RetroAchievementsSection);

    await fillAndLink(wrapper);

    expect(snackbarSuccess).toHaveBeenCalledWith("settings.ra-linked", {
      icon: "mdi-check-bold",
    });
    expect(snackbarError).toHaveBeenCalledWith("settings.ra-sync-failed", {
      icon: "mdi-close-circle",
    });
    expect(
      (wrapper.findAll("input")[1]!.element as HTMLInputElement).value,
    ).toBe("");
  });

  it("does not sync when the link is rejected", async () => {
    linkRetroAchievements.mockRejectedValue(httpError(400));
    const wrapper = mount(RetroAchievementsSection);

    await fillAndLink(wrapper);

    expect(refreshRetroAchievements).not.toHaveBeenCalled();
  });

  it("offers Sync to a user with a username but no stored login", async () => {
    storeAuth().user = userFixture({
      id: 1,
      ra_username: "me",
      ra_login_stored: false,
    });
    refreshRetroAchievements.mockResolvedValue({});
    const wrapper = mount(RetroAchievementsSection);

    expect(buttons(wrapper)).toHaveLength(2);
    await buttons(wrapper)[1]!.trigger("click");
    await flushPromises();

    expect(refreshRetroAchievements).toHaveBeenCalledWith({
      id: 1,
      incremental: true,
    });
  });

  it("keeps the buttons disabled while the request is in flight", async () => {
    let finish: (v: unknown) => void = () => {};
    linkRetroAchievements.mockReturnValue(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const wrapper = mount(RetroAchievementsSection);
    const inputs = wrapper.findAll("input");
    await inputs[0]!.setValue("raUser");
    await inputs[1]!.setValue("hunter2");

    await buttons(wrapper)[0]!.trigger("click");
    await buttons(wrapper)[0]!.trigger("click");
    expect(linkRetroAchievements).toHaveBeenCalledTimes(1);
    expect(buttons(wrapper)[0]!.attributes("disabled")).toBeDefined();

    finish({ data: {} });
    await flushPromises();
  });

  it.each([
    [400, "settings.ra-link-rejected"],
    [429, "settings.ra-link-rate-limited"],
    [502, "settings.ra-link-unreachable"],
    [504, "settings.ra-link-timeout"],
    [500, "settings.ra-link-failed"],
    [null, "settings.ra-link-failed"],
  ])("reports status %s and clears the password", async (status, key) => {
    linkRetroAchievements.mockRejectedValue(httpError(status));
    const wrapper = mount(RetroAchievementsSection);

    await fillAndLink(wrapper);

    expect(snackbarError).toHaveBeenCalledWith(key, {
      icon: "mdi-close-circle",
    });
    expect(fetchCurrentUser).not.toHaveBeenCalled();
    expect(
      (wrapper.findAll("input")[1]!.element as HTMLInputElement).value,
    ).toBe("");
  });
});

describe("RetroAchievementsSection linked state", () => {
  beforeEach(() => {
    storeAuth().user = userFixture({
      id: 1,
      ra_username: "me",
      ra_login_stored: true,
    });
  });

  it("shows no password field and offers Sync and Unlink", () => {
    const wrapper = mount(RetroAchievementsSection);

    expect(wrapper.find("input").exists()).toBe(false);
    expect(buttons(wrapper)).toHaveLength(2);
  });

  it("shows the token note", () => {
    const wrapper = mount(RetroAchievementsSection);

    expect(wrapper.find(".r-ra__note").exists()).toBe(true);
  });

  it("unlinks after confirmation", async () => {
    confirm.mockResolvedValue(true);
    unlinkRetroAchievements.mockResolvedValue({ data: {} });
    const wrapper = mount(RetroAchievementsSection);

    await buttons(wrapper)[1]!.trigger("click");
    await flushPromises();

    expect(unlinkRetroAchievements).toHaveBeenCalledWith({ id: 1 });
    expect(fetchCurrentUser).toHaveBeenCalledTimes(1);
  });

  it("does nothing when the confirmation is declined", async () => {
    confirm.mockResolvedValue(false);
    const wrapper = mount(RetroAchievementsSection);

    await buttons(wrapper)[1]!.trigger("click");
    await flushPromises();

    expect(unlinkRetroAchievements).not.toHaveBeenCalled();
  });

  it("reports a failed unlink", async () => {
    confirm.mockResolvedValue(true);
    unlinkRetroAchievements.mockRejectedValue(httpError(500));
    vi.spyOn(console, "error").mockImplementation(() => {});
    const wrapper = mount(RetroAchievementsSection);

    await buttons(wrapper)[1]!.trigger("click");
    await flushPromises();

    expect(snackbarError).toHaveBeenCalledWith("settings.ra-unlink-failed", {
      icon: "mdi-close-circle",
    });
  });

  it("starts an incremental sync", async () => {
    refreshRetroAchievements.mockResolvedValue({});
    const wrapper = mount(RetroAchievementsSection);

    await buttons(wrapper)[0]!.trigger("click");
    await flushPromises();

    expect(refreshRetroAchievements).toHaveBeenCalledWith({
      id: 1,
      incremental: true,
    });
  });
});

describe("RetroAchievementsSection background sync", () => {
  it("reloads the user once the background sync finishes", () => {
    mount(RetroAchievementsSection);
    socketHandlers.get("ra:synced")?.({ ok: true });

    expect(fetchCurrentUser).toHaveBeenCalledTimes(1);
    expect(snackbarError).not.toHaveBeenCalled();
  });

  it("reports a failed background sync and still reloads the user", () => {
    mount(RetroAchievementsSection);
    socketHandlers.get("ra:synced")?.({ ok: false });

    expect(snackbarError).toHaveBeenCalledWith("settings.ra-sync-failed", {
      icon: "mdi-close-circle",
    });
    expect(fetchCurrentUser).toHaveBeenCalledTimes(1);
  });
});
