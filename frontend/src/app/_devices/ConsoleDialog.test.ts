import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConsoleProbeResponse, DeviceSchema } from "@/__generated__";
import deviceApi from "@/app/services/api/device";
import ConsoleDialog from "./ConsoleDialog.vue";

vi.mock("vue-i18n");
vi.mock("@/app/services/api/device", () => ({
  default: { probeConsole: vi.fn() },
}));

const probeConsole = vi.mocked(deviceApi.probeConsole);

function answers(data: ConsoleProbeResponse) {
  probeConsole.mockResolvedValue({ data } as Awaited<
    ReturnType<typeof deviceApi.probeConsole>
  >);
}

const RDialog = {
  template: `<div><slot name="header" /><slot name="content" /><slot name="footer" /></div>`,
};

const RForm = {
  emits: ["update:modelValue", "submit"],
  mounted(this: { $emit: (e: string, v: boolean) => void }) {
    this.$emit("update:modelValue", true);
  },
  methods: {
    // Every field here is required, so a blank one fails validation.
    validate(this: { $el: HTMLFormElement }) {
      const fields = this.$el.querySelectorAll<
        HTMLInputElement | HTMLSelectElement
      >("input, select");
      return { valid: [...fields].every((f) => f.value.trim() !== "") };
    },
  },
  template: `<form><slot /></form>`,
};

const RTextField = {
  props: {
    modelValue: { type: [String, Number], default: "" },
    label: { type: String, default: "" },
  },
  emits: ["update:modelValue"],
  template: `<input :data-label="label" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
};

const RSelect = {
  props: {
    modelValue: { type: String, default: null },
    items: { type: Array, default: () => [] },
    label: { type: String, default: "" },
    disabled: { type: Boolean, default: false },
  },
  emits: ["update:modelValue"],
  template: `
    <select :data-label="label" :value="modelValue" :disabled="disabled" @change="$emit('update:modelValue', $event.target.value)">
      <option v-for="item in items" :key="item.value" :value="item.value">{{ item.title }}</option>
    </select>`,
};

const RButton = {
  props: { prependIcon: { type: String, default: "" } },
  emits: ["click"],
  template: `<button type="button" :data-icon="prependIcon" @click="$emit('click')"><slot /></button>`,
};

const RAlert = {
  props: {
    type: { type: String, default: "" },
    text: { type: String, default: "" },
  },
  template: `<p :data-type="type">{{ text }}</p>`,
};

function mountDialog(device: DeviceSchema | null = null) {
  return mount(ConsoleDialog, {
    props: { modelValue: true, device },
    global: { stubs: { RDialog, RForm, RTextField, RSelect, RButton, RAlert } },
  });
}

type Wrapper = ReturnType<typeof mountDialog>;

function field(wrapper: Wrapper, label: string) {
  return wrapper.get(`[data-label='${label}']`);
}

function value(wrapper: Wrapper, label: string) {
  return (field(wrapper, label).element as HTMLInputElement).value;
}

async function testConnection(wrapper: Wrapper) {
  await wrapper.get("[data-icon='mdi-lan-connect']").trigger("click");
  await flushPromises();
}

function options(wrapper: Wrapper) {
  return field(wrapper, "settings.console-user")
    .findAll("option")
    .map((o) => [o.attributes("value"), o.text()]);
}

async function save(wrapper: Wrapper) {
  await wrapper.get("[data-icon='mdi-check']").trigger("click");
  await flushPromises();
  return wrapper.emitted("submit")?.[0]?.[0];
}

function ps4Device(): DeviceSchema {
  return {
    id: "ps4",
    user_id: 1,
    name: "Bedroom",
    platform: "PS4",
    client: "ps4",
    client_version: null,
    ip_address: "192.168.1.177",
    mac_address: null,
    hostname: null,
    client_device_identifier: null,
    sync_mode: "push_pull",
    sync_enabled: true,
    sync_config: { ftp_port: 2121, user_id: "1cabafc9" },
    capabilities: null,
    last_seen: null,
    created_at: "2026-10-24T00:00:00Z",
    updated_at: "2026-10-24T00:00:00Z",
  };
}

describe("ConsoleDialog", () => {
  beforeEach(() => {
    probeConsole.mockReset();
  });

  it("submits a new PS3 with its settings", async () => {
    const wrapper = mountDialog();
    await field(wrapper, "settings.console-ip-address").setValue(
      " 192.168.1.115 ",
    );
    await field(wrapper, "settings.console-user").setValue("00000001");

    expect(await save(wrapper)).toEqual({
      client: "ps3",
      name: "settings.console-ps3",
      ip_address: "192.168.1.115",
      sync_config: { ftp_port: 21, user_id: "00000001" },
    });
  });

  it("takes a PS4's defaults when the kind changes", async () => {
    const wrapper = mountDialog();

    await field(wrapper, "settings.console-kind").setValue("ps4");

    expect(value(wrapper, "settings.console-ftp-port")).toBe("2121");
    expect(value(wrapper, "common.name")).toBe("settings.console-ps4");
  });

  it("keeps a port and name the user typed when the kind changes", async () => {
    const wrapper = mountDialog();
    await field(wrapper, "settings.console-ftp-port").setValue("2222");
    await field(wrapper, "common.name").setValue("Den");

    await field(wrapper, "settings.console-kind").setValue("ps4");

    expect(value(wrapper, "settings.console-ftp-port")).toBe("2222");
    expect(value(wrapper, "common.name")).toBe("Den");
  });

  it("opens an edited console with its settings and a fixed kind", async () => {
    const wrapper = mountDialog(ps4Device());
    await flushPromises();

    expect(value(wrapper, "settings.console-kind")).toBe("ps4");
    expect(field(wrapper, "settings.console-kind").attributes()).toHaveProperty(
      "disabled",
    );
    expect(value(wrapper, "settings.console-ip-address")).toBe("192.168.1.177");
    expect(value(wrapper, "settings.console-user")).toBe("1cabafc9");
    expect(await save(wrapper)).toMatchObject({
      client: "ps4",
      name: "Bedroom",
      sync_config: { ftp_port: 2121, user_id: "1cabafc9" },
    });
  });

  it("lists the profiles a test finds and picks the first", async () => {
    answers({
      reachable: true,
      is_ftp: true,
      users: [
        { id: "00000001", name: "Fil2k" },
        { id: "00000002", name: null },
      ],
    });
    const wrapper = mountDialog();
    await field(wrapper, "settings.console-ip-address").setValue(
      "192.168.1.115",
    );

    await testConnection(wrapper);

    expect(probeConsole).toHaveBeenCalledWith({
      client: "ps3",
      ip_address: "192.168.1.115",
      ftp_port: 21,
    });
    expect(field(wrapper, "settings.console-user").element.tagName).toBe(
      "SELECT",
    );
    expect(options(wrapper)).toEqual([
      ["00000001", "Fil2k (00000001)"],
      ["00000002", "00000002"],
    ]);
    expect(wrapper.get("[data-type='success']").text()).toBe(
      "settings.console-test-ok",
    );
    expect(await save(wrapper)).toMatchObject({
      sync_config: { user_id: "00000001" },
    });
  });

  it("keeps an edited console's profile when the test does not list it", async () => {
    answers({
      reachable: true,
      is_ftp: true,
      users: [{ id: "2b3c4d5e", name: "Guest" }],
    });
    const wrapper = mountDialog(ps4Device());
    await flushPromises();

    await testConnection(wrapper);

    expect(options(wrapper)).toEqual([
      ["1cabafc9", "1cabafc9"],
      ["2b3c4d5e", "Guest (2b3c4d5e)"],
    ]);
    expect(value(wrapper, "settings.console-user")).toBe("1cabafc9");
  });

  it.each([
    [
      { reachable: false, is_ftp: false, users: [] },
      "settings.console-test-unreachable",
    ],
    [
      { reachable: true, is_ftp: false, users: [] },
      "settings.console-test-no-ftp",
    ],
    [
      { reachable: true, is_ftp: true, users: [] },
      "settings.console-test-no-users",
    ],
  ])("warns when the test finds %o", async (result, message) => {
    answers(result);
    const wrapper = mountDialog();
    await field(wrapper, "settings.console-ip-address").setValue(
      "192.168.1.115",
    );

    await testConnection(wrapper);

    expect(wrapper.get("[data-type='warning']").text()).toBe(message);
    expect(field(wrapper, "settings.console-user").element.tagName).toBe(
      "INPUT",
    );
  });

  it("does not save a console without an address or user profile", async () => {
    const wrapper = mountDialog();

    expect(await save(wrapper)).toBeUndefined();
  });

  it.each(["0", "70000", "21.5"])(
    "neither tests nor saves port %s",
    async (ftpPort) => {
      const wrapper = mountDialog();
      await field(wrapper, "settings.console-ip-address").setValue(
        "192.168.1.115",
      );
      await field(wrapper, "settings.console-user").setValue("00000001");
      await field(wrapper, "settings.console-ftp-port").setValue(ftpPort);

      await testConnection(wrapper);

      expect(probeConsole).not.toHaveBeenCalled();
      expect(await save(wrapper)).toBeUndefined();
    },
  );

  it("shows the server's error", async () => {
    probeConsole.mockRejectedValue(new Error("off the local network"));
    const wrapper = mountDialog();
    await field(wrapper, "settings.console-ip-address").setValue("8.8.8.8");

    await testConnection(wrapper);

    expect(wrapper.get("[data-type='error']").text()).toBe(
      "off the local network",
    );
  });

  it("drops the result when the address changes", async () => {
    answers({
      reachable: true,
      is_ftp: true,
      users: [{ id: "00000001", name: "Fil2k" }],
    });
    const wrapper = mountDialog();
    await field(wrapper, "settings.console-ip-address").setValue(
      "192.168.1.115",
    );
    await testConnection(wrapper);

    await field(wrapper, "settings.console-ip-address").setValue(
      "192.168.1.116",
    );

    expect(wrapper.find("[data-type='success']").exists()).toBe(false);
    expect(field(wrapper, "settings.console-user").element.tagName).toBe(
      "INPUT",
    );
    expect(value(wrapper, "settings.console-user")).toBe("00000001");
  });
});
