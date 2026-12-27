import { shallowMount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import type { FirmwareSchema } from "@/__generated__";
import HashChip from "@/app/components/shared/HashChip.vue";
import type { Platform } from "@/app/stores/platforms";
import { platformFixture } from "@/app/utils/platform.fixtures";
import FirmwareTab from "./FirmwareTab.vue";

vi.mock("vue-i18n", () => ({
  useI18n: () => ({ t: (key: string, fallback?: string) => fallback ?? key }),
}));

vi.mock("@/app/services/api/firmware", () => ({
  default: {
    getFirmware: vi.fn(),
    uploadFirmware: vi.fn(),
    deleteFirmware: vi.fn(),
  },
}));

vi.mock("@/app/stores/platforms", () => ({
  default: () => ({ update: vi.fn() }),
}));

vi.mock("@/app/stores/galleryRoms", () => ({
  default: () => ({ currentPlatform: null, setCurrentPlatform: vi.fn() }),
}));

vi.mock("@/app/composables/useCan", () => ({
  useCan: () => ({ value: true }),
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: vi.fn(), success: vi.fn(), warning: vi.fn() }),
}));

const CRC = "aabbccdd";
const MD5 = "0123456789abcdef0123456789abcdef";
const SHA1 = "0123456789abcdef0123456789abcdef01234567";

function firmware(overrides: Partial<FirmwareSchema> = {}): FirmwareSchema {
  return {
    id: 1,
    file_name: "disksys.rom",
    file_name_no_tags: "disksys",
    file_name_no_ext: "disksys",
    file_extension: "rom",
    file_path: "fds",
    file_size_bytes: 8192,
    full_path: "fds/disksys.rom",
    is_verified: true,
    crc_hash: CRC,
    md5_hash: MD5,
    sha1_hash: SHA1,
    missing_from_fs: false,
    platform_id: 1,
    created_at: "",
    updated_at: "",
    ...overrides,
  };
}

function platform(firmwareList: FirmwareSchema[]): Platform {
  return platformFixture({
    slug: "fds",
    name: "Family Computer Disk System",
    firmware_count: firmwareList.length,
    firmware: firmwareList,
  });
}

function mountTab(firmwareList: FirmwareSchema[]) {
  return shallowMount(FirmwareTab, {
    props: { platform: platform(firmwareList) },
    global: {
      // The whole tab is wrapped in a dropzone whose default slot holds
      // the list, and a stubbed component does not render its slots.
      stubs: { RDropzone: { template: "<div><slot /></div>" } },
    },
  });
}

function chipEntries(wrapper: ReturnType<typeof mountTab>) {
  return wrapper
    .findAllComponents(HashChip)
    .map((c) => [c.props("label"), c.props("value")]);
}

describe("FirmwareTab", () => {
  // #4082: the MD5 used to render as a plain chip with no copy affordance
  // and `user-select: none`, and CRC / SHA-1 were never shown at all.
  it("renders a copyable chip for every stored hash", () => {
    const wrapper = mountTab([firmware()]);

    expect(chipEntries(wrapper)).toEqual([
      ["SHA-1", SHA1],
      ["MD5", MD5],
      ["CRC", CRC],
    ]);
  });

  it("skips hashes the firmware record does not carry", () => {
    const wrapper = mountTab([firmware({ crc_hash: "", sha1_hash: "" })]);

    expect(chipEntries(wrapper)).toEqual([["MD5", MD5]]);
  });
});

describe("FirmwareTab key files", () => {
  // rom-converto reads key files from the platform's firmware folder.
  it("doesn't mark key files as unused", () => {
    const wrapper = mountTab([
      firmware({ id: 1, file_name: "prod.keys" }),
      firmware({ id: 2, file_name: "psp.keys" }),
      firmware({ id: 3, file_name: "aes_keys.txt" }),
    ]);

    const keyChips = wrapper
      .findAllComponents({ name: "RChip" })
      .filter((c) => c.props("prependIcon") === "mdi-key-outline");
    expect(keyChips).toHaveLength(0);
  });
});

describe("FirmwareTab selection", () => {
  const rows = [
    firmware({ id: 1 }),
    firmware({ id: 2, file_name: "bios.bin" }),
    firmware({ id: 3, file_name: "boot.rom" }),
  ];

  function boxes(wrapper: ReturnType<typeof mountTab>) {
    return wrapper.findAllComponents({ name: "RCheckbox" });
  }

  function checked(wrapper: ReturnType<typeof mountTab>) {
    return boxes(wrapper)
      .slice(1)
      .map((box) => box.props("modelValue"));
  }

  it("checks and unchecks a single row", async () => {
    const wrapper = mountTab(rows);

    await boxes(wrapper)[2]!.vm.$emit("update:modelValue", true);
    expect(checked(wrapper)).toEqual([false, true, false]);

    await boxes(wrapper)[2]!.vm.$emit("update:modelValue", false);
    expect(checked(wrapper)).toEqual([false, false, false]);
  });

  it("selects everything from the header, then clears it", async () => {
    const wrapper = mountTab(rows);
    const header = () => boxes(wrapper)[0]!;

    await header().vm.$emit("update:modelValue", true);
    expect(checked(wrapper)).toEqual([true, true, true]);
    expect(header().props("modelValue")).toBe(true);
    expect(header().props("indeterminate")).toBe(false);

    await header().vm.$emit("update:modelValue", false);
    expect(checked(wrapper)).toEqual([false, false, false]);
  });

  it("marks the header mixed while only some rows are checked", async () => {
    const wrapper = mountTab(rows);

    await boxes(wrapper)[1]!.vm.$emit("update:modelValue", true);

    expect(boxes(wrapper)[0]?.props("modelValue")).toBe(false);
    expect(boxes(wrapper)[0]?.props("indeterminate")).toBe(true);
  });
});
