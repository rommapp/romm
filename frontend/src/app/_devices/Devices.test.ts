import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DeviceSchema } from "@/__generated__";
import deviceApi from "@/app/services/api/device";
import syncApi from "@/app/services/api/sync";
import storeAuth from "@/app/stores/auth";
import { userFixture } from "@/app/utils/user.fixtures";
import Devices from "./Devices.page.vue";

const mocks = vi.hoisted(() => ({
  confirm: vi.fn(),
  snackbarError: vi.fn(),
  snackbarSuccess: vi.fn(),
  socketHandlers: new Map<string, (payload: unknown) => void>(),
}));

vi.mock("vue-i18n");
vi.mock("@/app/services/api/device", () => ({
  default: {
    fetchDevices: vi.fn(),
    updateDevice: vi.fn(),
    deleteDevice: vi.fn(),
  },
}));
vi.mock("@/app/services/api/sync", () => ({
  default: { registerDevice: vi.fn(), triggerPushPull: vi.fn() },
}));
vi.mock("@/app/composables/useSocketEvent", () => ({
  useSocketEvent: (event: string, handler: (payload: unknown) => void) => {
    mocks.socketHandlers.set(event, handler);
    return { off: vi.fn() };
  },
}));
vi.mock("@/app/composables/useConfirm", () => ({
  useConfirm: () => mocks.confirm,
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({
    success: mocks.snackbarSuccess,
    error: mocks.snackbarError,
  }),
}));

function device(overrides: Partial<DeviceSchema> = {}): DeviceSchema {
  return {
    id: "dev-a",
    user_id: 1,
    name: "Firefox on macOS",
    platform: "Web",
    client: "web",
    client_version: null,
    ip_address: null,
    mac_address: null,
    hostname: null,
    client_device_identifier: null,
    sync_mode: "api",
    sync_enabled: true,
    sync_config: null,
    capabilities: null,
    last_seen: "2026-10-01T00:00:00Z",
    created_at: "2026-09-01T00:00:00Z",
    updated_at: "2026-09-01T00:00:00Z",
    ...overrides,
  };
}

const RTable = {
  props: {
    items: { type: Array, default: () => [] },
    emptyMessage: { type: String, default: "" },
  },
  template: `
    <div>
      <div v-for="row in items" :key="row.id" class="row" :data-id="row.id">
        <slot name="cell.name" :row="row" />
        <slot name="cell.last_seen" :row="row" />
        <slot name="cell.sync" :row="row" />
        <slot name="cell.actions" :row="row" />
      </div>
      <p v-if="!items.length" class="empty">{{ emptyMessage }}</p>
    </div>`,
};

const RSwitch = {
  props: {
    modelValue: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
  },
  emits: ["update:modelValue"],
  template: `<button type="button" class="switch" :data-on="modelValue" :disabled="disabled" @click="$emit('update:modelValue', !modelValue)" />`,
};

const RButton = {
  props: { icon: { type: String, default: "" } },
  emits: ["click"],
  template: `<button type="button" :data-icon="icon" @click="$emit('click')"><slot /></button>`,
};

const RenameDeviceDialog = {
  name: "RenameDeviceDialog",
  props: {
    modelValue: { type: Boolean, default: false },
    name: { type: String, default: "" },
  },
  emits: ["update:modelValue", "submit"],
  template: `<div class="rename" :data-open="modelValue" :data-name="name" />`,
};

const ConsoleDialog = {
  name: "ConsoleDialog",
  props: {
    modelValue: { type: Boolean, default: false },
    device: { type: Object, default: null },
  },
  emits: ["update:modelValue", "submit"],
  template: `<div class="console-dialog" :data-open="modelValue" />`,
};

const ps3 = (overrides: Partial<DeviceSchema> = {}) =>
  device({
    id: "ps3",
    name: "PS3",
    platform: "PS3",
    client: "ps3",
    ip_address: "192.168.1.115",
    sync_mode: "push_pull",
    sync_config: { ftp_port: 21, user_id: "00000001" },
    ...overrides,
  });

const draft = {
  client: "ps3",
  name: "PS3",
  ip_address: "192.168.1.115",
  sync_config: { ftp_port: 21, user_id: "00000001" },
};

function signIn(scopes: string[]) {
  storeAuth().setCurrentUser(userFixture({ id: 1, oauth_scopes: scopes }));
}

function mountDevices() {
  return mount(Devices, {
    global: {
      stubs: {
        RTable,
        RSwitch,
        RButton,
        RChip: { template: "<span class='chip'><slot /></span>" },
        RenameDeviceDialog,
        ConsoleDialog,
        DocsLink: true,
      },
    },
  });
}

function row(wrapper: ReturnType<typeof mountDevices>, id: string) {
  return wrapper.get(`.row[data-id='${id}']`);
}

beforeEach(() => {
  mocks.socketHandlers.clear();
  localStorage.clear();
  signIn(["devices.read", "devices.write"]);
  vi.mocked(deviceApi.fetchDevices).mockResolvedValue({
    data: [
      device({
        id: "dev-old",
        name: "Steam Deck",
        platform: "Linux",
        client: "argosy",
        last_seen: "2026-01-01T00:00:00Z",
      }),
      device(),
    ],
  } as never);
});

describe("Devices", () => {
  it("lists the most recently active first and marks this browser", async () => {
    localStorage.setItem("romm:browser-device:1", "dev-a");
    const wrapper = mountDevices();
    await flushPromises();

    const ids = wrapper.findAll(".row").map((r) => r.attributes("data-id"));
    expect(ids).toEqual(["dev-a", "dev-old"]);
    expect(row(wrapper, "dev-a").find(".chip").text()).toBe(
      "settings.device-this-browser",
    );
    expect(row(wrapper, "dev-old").find(".chip").exists()).toBe(false);
    expect(row(wrapper, "dev-old").text()).toContain("Linux · argosy");
  });

  it("shows the empty state when there are no devices", async () => {
    vi.mocked(deviceApi.fetchDevices).mockResolvedValue({ data: [] } as never);
    const wrapper = mountDevices();
    await flushPromises();

    expect(wrapper.get(".empty").text()).toBe("settings.devices-empty");
  });

  it("turns sync off at once and keeps it off once saved", async () => {
    vi.mocked(deviceApi.updateDevice).mockResolvedValue({
      data: device({ sync_enabled: false }),
    } as never);
    const wrapper = mountDevices();
    await flushPromises();

    await row(wrapper, "dev-a").get(".switch").trigger("click");
    expect(row(wrapper, "dev-a").get(".switch").attributes("data-on")).toBe(
      "false",
    );
    await flushPromises();

    expect(deviceApi.updateDevice).toHaveBeenCalledWith("dev-a", {
      sync_enabled: false,
    });
    expect(row(wrapper, "dev-a").get(".switch").attributes("data-on")).toBe(
      "false",
    );
  });

  it("restores the switch when the change fails", async () => {
    vi.mocked(deviceApi.updateDevice).mockRejectedValue(new Error("offline"));
    const wrapper = mountDevices();
    await flushPromises();

    await row(wrapper, "dev-a").get(".switch").trigger("click");
    await flushPromises();

    expect(row(wrapper, "dev-a").get(".switch").attributes("data-on")).toBe(
      "true",
    );
    expect(mocks.snackbarError).toHaveBeenCalled();
  });

  it("renames a device", async () => {
    vi.mocked(deviceApi.updateDevice).mockResolvedValue({
      data: device({ name: "Living room" }),
    } as never);
    const wrapper = mountDevices();
    await flushPromises();

    await row(wrapper, "dev-a")
      .get("[data-icon='mdi-pencil-outline']")
      .trigger("click");
    const dialog = wrapper.findComponent(RenameDeviceDialog);
    expect(dialog.props()).toMatchObject({
      modelValue: true,
      name: "Firefox on macOS",
    });
    dialog.vm.$emit("submit", "Living room");
    await flushPromises();

    expect(deviceApi.updateDevice).toHaveBeenCalledWith("dev-a", {
      name: "Living room",
    });
    expect(row(wrapper, "dev-a").text()).toContain("Living room");
    expect(dialog.props("modelValue")).toBe(false);
  });

  it("deletes a device only once confirmed", async () => {
    vi.mocked(deviceApi.deleteDevice).mockResolvedValue({} as never);
    const wrapper = mountDevices();
    await flushPromises();
    const deleteButton = () =>
      row(wrapper, "dev-old").get("[data-icon='mdi-trash-can-outline']");

    mocks.confirm.mockResolvedValueOnce(false);
    await deleteButton().trigger("click");
    await flushPromises();
    expect(deviceApi.deleteDevice).not.toHaveBeenCalled();

    mocks.confirm.mockResolvedValueOnce(true);
    await deleteButton().trigger("click");
    await flushPromises();

    expect(mocks.confirm).toHaveBeenLastCalledWith(
      expect.objectContaining({ tone: "danger" }),
    );
    expect(deviceApi.deleteDevice).toHaveBeenCalledWith("dev-old");
    expect(wrapper.find(".row[data-id='dev-old']").exists()).toBe(false);
  });

  it("is read-only without devices.write", async () => {
    signIn(["devices.read"]);
    const wrapper = mountDevices();
    await flushPromises();

    expect(
      row(wrapper, "dev-a").get(".switch").attributes("disabled"),
    ).toBeDefined();
    expect(row(wrapper, "dev-a").find("[data-icon]").exists()).toBe(false);
  });

  describe("consoles", () => {
    beforeEach(() => {
      vi.mocked(deviceApi.fetchDevices).mockResolvedValue({
        data: [ps3()],
      } as never);
    });

    it("shows the address and offers sync and settings instead of rename", async () => {
      const wrapper = mountDevices();
      await flushPromises();

      expect(row(wrapper, "ps3").text()).toContain("PS3 · 192.168.1.115");
      expect(
        row(wrapper, "ps3").find("[data-icon='mdi-pencil-outline']").exists(),
      ).toBe(false);
      expect(
        row(wrapper, "ps3").find("[data-icon='mdi-cog-outline']").exists(),
      ).toBe(true);
    });

    it("syncs a console on request", async () => {
      vi.mocked(syncApi.triggerPushPull).mockResolvedValue({} as never);
      const wrapper = mountDevices();
      await flushPromises();

      await row(wrapper, "ps3").get("[data-icon='mdi-sync']").trigger("click");
      await flushPromises();

      expect(syncApi.triggerPushPull).toHaveBeenCalledWith("ps3");
      expect(mocks.snackbarSuccess).toHaveBeenCalled();
    });

    it("registers a console from the dialog as a push-pull device", async () => {
      vi.mocked(syncApi.registerDevice).mockResolvedValue({} as never);
      const wrapper = mountDevices();
      await flushPromises();

      await wrapper.get("button").trigger("click");
      const dialog = wrapper.findComponent(ConsoleDialog);
      expect(dialog.props()).toMatchObject({ modelValue: true, device: null });
      dialog.vm.$emit("submit", draft);
      await flushPromises();

      expect(syncApi.registerDevice).toHaveBeenCalledWith({
        ...draft,
        platform: "PS3",
        sync_mode: "push_pull",
        allow_duplicate: true,
      });
      expect(deviceApi.fetchDevices).toHaveBeenCalledTimes(2);
      expect(dialog.props("modelValue")).toBe(false);
    });

    it("edits a console through the device update", async () => {
      vi.mocked(deviceApi.updateDevice).mockResolvedValue({
        data: ps3({ ip_address: "192.168.1.20" }),
      } as never);
      const wrapper = mountDevices();
      await flushPromises();

      await row(wrapper, "ps3")
        .get("[data-icon='mdi-cog-outline']")
        .trigger("click");
      const dialog = wrapper.findComponent(ConsoleDialog);
      expect(dialog.props("device")).toMatchObject({ id: "ps3" });
      dialog.vm.$emit("submit", { ...draft, ip_address: "192.168.1.20" });
      await flushPromises();

      expect(deviceApi.updateDevice).toHaveBeenCalledWith("ps3", {
        name: "PS3",
        ip_address: "192.168.1.20",
        sync_config: draft.sync_config,
      });
      expect(row(wrapper, "ps3").text()).toContain("192.168.1.20");
    });

    it("keeps the dialog open when saving fails", async () => {
      vi.mocked(syncApi.registerDevice).mockRejectedValue(new Error("400"));
      const wrapper = mountDevices();
      await flushPromises();

      await wrapper.get("button").trigger("click");
      const dialog = wrapper.findComponent(ConsoleDialog);
      dialog.vm.$emit("submit", draft);
      await flushPromises();

      expect(mocks.snackbarError).toHaveBeenCalled();
      expect(dialog.props("modelValue")).toBe(true);
    });

    it("reports a failed sync of a listed console", async () => {
      mountDevices();
      await flushPromises();

      mocks.socketHandlers.get("sync:error")?.({
        device_id: "ps3",
        error: "Could not connect",
      });
      mocks.socketHandlers.get("sync:error")?.({ device_id: "other" });

      expect(mocks.snackbarError).toHaveBeenCalledTimes(1);
    });

    it("refreshes the list when a console sync completes", async () => {
      mountDevices();
      await flushPromises();

      mocks.socketHandlers.get("sync:completed")?.({ device_id: "ps3" });
      await flushPromises();

      expect(deviceApi.fetchDevices).toHaveBeenCalledTimes(2);
    });
  });
});
