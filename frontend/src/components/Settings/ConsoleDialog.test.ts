import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { DeviceSchema } from "@/__generated__";
import ConsoleDialog from "./ConsoleDialog.vue";

vi.mock("vue-i18n");

const RDialog = {
  template: `<div><slot name="header" /><slot name="content" /><slot name="footer" /></div>`,
};

const RForm = {
  emits: ["update:modelValue", "submit"],
  mounted(this: { $emit: (e: string, v: boolean) => void }) {
    this.$emit("update:modelValue", true);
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

const RAlert = { template: `<p />` };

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

async function save(wrapper: Wrapper) {
  await wrapper.get("[data-icon='mdi-check']").trigger("click");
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
});
