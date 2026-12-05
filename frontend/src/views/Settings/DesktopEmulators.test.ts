import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import storePlatforms from "@/stores/platforms";
import type {
  EmulatorOption,
  EmulatorOverview,
  PlatformEmulatorOverview,
} from "@/types/rommNative";
import { platformFixture } from "@/utils/platform.fixtures";
import DesktopEmulators from "./DesktopEmulators.vue";

const mocks = vi.hoisted(() => ({
  canManage: { value: true },
  fetchEmulatorOverview: vi.fn(),
  setPlatformEmulator: vi.fn(),
  rescanEmulators: vi.fn(),
  locateRetroArch: vi.fn(),
  chooseEmulatorFolder: vi.fn(),
  openNativeSettings: vi.fn(),
  probe: vi.fn(),
  snackbarError: vi.fn(),
}));

vi.mock("vue-i18n");
vi.mock("@/services/native", () => ({
  canManageEmulators: () => mocks.canManage.value,
  fetchEmulatorOverview: mocks.fetchEmulatorOverview,
  setPlatformEmulator: mocks.setPlatformEmulator,
  rescanEmulators: mocks.rescanEmulators,
  locateRetroArch: mocks.locateRetroArch,
  chooseEmulatorFolder: mocks.chooseEmulatorFolder,
  openNativeSettings: mocks.openNativeSettings,
}));
vi.mock("@/stores/native", () => ({
  useNativeStore: () => ({ probe: mocks.probe }),
}));
vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: mocks.snackbarError, success: vi.fn() }),
}));
vi.mock("@/utils", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/utils")>()),
  getSupportedEJSCores: () => ["snes9x", "bsnes"],
}));

const RTable = {
  props: { items: { type: Array, default: () => [] } },
  template: `
    <div>
      <div v-for="row in items" :key="row.slug" class="row" :data-slug="row.slug">
        <slot name="cell.platform" :row="row" />
        <slot name="cell.launcher" :row="row" />
        <slot name="cell.status" :row="row" />
      </div>
    </div>`,
};

const RSelect = {
  props: {
    modelValue: { type: String, default: "" },
    items: { type: Array, default: () => [] },
    disabled: { type: Boolean, default: false },
  },
  emits: ["update:modelValue"],
  template: `
    <select :value="modelValue" :disabled="disabled"
      @change="$emit('update:modelValue', $event.target.value)">
      <option v-for="item in items" :key="item.value" :value="item.value">
        {{ item.title }}
      </option>
    </select>`,
};

const RButton = {
  props: { loading: { type: Boolean, default: false } },
  emits: ["click"],
  template: `<button type="button" @click="$emit('click')"><slot /></button>`,
};

const RSegmentedControl = {
  props: {
    modelValue: { type: String, default: "all" },
    items: { type: Array, default: () => [] },
  },
  emits: ["update:modelValue"],
  template: `<div class="filters">
    <button v-for="item in items" :key="item.id" type="button"
      :class="'filter-' + item.id" @click="$emit('update:modelValue', item.id)" />
  </div>`,
};

const SettingsSection = {
  template: `<section><slot name="header-actions" /><slot /></section>`,
};

function core(
  name: string,
  availability: EmulatorOption["availability"] = "installed",
): EmulatorOption {
  return {
    id: `retroarch:${name}`,
    kind: "retroarch",
    label: "RetroArch",
    core: name,
    availability,
  };
}

function answer(
  patch: Partial<PlatformEmulatorOverview> = {},
): PlatformEmulatorOverview {
  return {
    source: "auto",
    selected: core("snes9x"),
    chosen: null,
    options: [core("snes9x"), core("bsnes")],
    why: "",
    ...patch,
  };
}

function overview(
  platforms: Record<string, PlatformEmulatorOverview>,
): EmulatorOverview {
  return {
    emulators: [
      {
        id: "retroarch",
        label: "RetroArch",
        found: true,
        path: "/usr/bin/retroarch",
        how: "standard",
        platforms: [],
        coreCount: 4,
      },
      {
        id: "pcsx2",
        label: "PCSX2",
        found: false,
        path: null,
        how: null,
        platforms: ["ps2"],
      },
    ],
    platforms,
    canChooseFolder: false,
  };
}

async function mountPage(platforms: Record<string, PlatformEmulatorOverview>) {
  mocks.fetchEmulatorOverview.mockResolvedValue(overview(platforms));
  const store = storePlatforms();
  store.allPlatforms = Object.keys(platforms).map((slug, i) =>
    platformFixture({
      id: i + 1,
      slug,
      name: slug.toUpperCase(),
      display_name: slug.toUpperCase(),
      rom_count: 3,
    }),
  );
  vi.spyOn(store, "fetchPlatforms").mockResolvedValue(store.allPlatforms);
  const wrapper = mount(DesktopEmulators, {
    global: {
      stubs: {
        RTable,
        RSelect,
        RButton,
        RSegmentedControl,
        SettingsSection,
        RChip: { template: "<span class='chip'><slot /></span>" },
      },
    },
  });
  await flushPromises();
  return wrapper;
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.canManage.value = true;
  mocks.setPlatformEmulator.mockResolvedValue(true);
  mocks.rescanEmulators.mockResolvedValue(undefined);
  mocks.locateRetroArch.mockResolvedValue(false);
  mocks.chooseEmulatorFolder.mockResolvedValue(false);
});

describe("DesktopEmulators", () => {
  it("asks the shell about the library's platforms with their cores", async () => {
    await mountPage({ snes: answer() });
    expect(mocks.fetchEmulatorOverview).toHaveBeenCalledWith([
      { platformSlug: "snes", cores: ["snes9x", "bsnes"] },
    ]);
  });

  it("shows what runs and why, in the page's own words", async () => {
    const wrapper = await mountPage({ snes: answer() });
    const row = wrapper.get(".row[data-slug='snes']");
    expect(row.text()).toContain("settings.desktop-emulators-why-auto-core");
    expect(row.text()).toContain("settings.desktop-emulators-status-ready");
  });

  it("lists the emulators this computer has and lacks", async () => {
    const wrapper = await mountPage({ snes: answer() });
    expect(wrapper.text()).toContain("PCSX2");
    expect(wrapper.text()).toContain("settings.desktop-emulators-not-found");
    expect(wrapper.text()).toContain("/usr/bin/retroarch");
  });

  it("saves a pick as an emulator id and refreshes what the library shows", async () => {
    const wrapper = await mountPage({ snes: answer() });
    await wrapper.get("select").setValue("retroarch:bsnes");
    await flushPromises();
    expect(mocks.setPlatformEmulator).toHaveBeenCalledWith("snes", {
      kind: "retroarch",
      core: "bsnes",
    });
    expect(mocks.probe).toHaveBeenCalledWith(["snes"], { force: true });
    // Read again, so what the page shows is the shell's answer.
    expect(mocks.fetchEmulatorOverview).toHaveBeenCalledTimes(2);
  });

  it("puts a platform back on Auto with a null pick", async () => {
    const wrapper = await mountPage({
      snes: answer({ source: "chosen", chosen: "retroarch:bsnes" }),
    });
    await wrapper.get("select").setValue("auto");
    await flushPromises();
    expect(mocks.setPlatformEmulator).toHaveBeenCalledWith("snes", null);
  });

  it("says so, and reads the shell again, when a pick cannot be saved", async () => {
    mocks.setPlatformEmulator.mockResolvedValue(false);
    const wrapper = await mountPage({ snes: answer() });
    await wrapper.get("select").setValue("retroarch:bsnes");
    await flushPromises();
    expect(mocks.snackbarError).toHaveBeenCalledWith(
      "settings.desktop-emulators-save-failed",
    );
    expect(mocks.probe).not.toHaveBeenCalled();
    expect(mocks.fetchEmulatorOverview).toHaveBeenCalledTimes(2);
  });

  it("locks a platform that a row in the config file runs", async () => {
    const wrapper = await mountPage({
      dc: answer({
        source: "config-row",
        selected: null,
        rowLabel: "Flycast",
        options: [],
      }),
    });
    const select = wrapper.get("select");
    expect(select.attributes("disabled")).toBeDefined();
    expect(wrapper.text()).toContain(
      "settings.desktop-emulators-why-config-row",
    );
    expect(mocks.setPlatformEmulator).not.toHaveBeenCalled();
  });

  it("filters to the platforms that need attention", async () => {
    const wrapper = await mountPage({
      snes: answer(),
      ps3: answer({ source: "none", selected: null, options: [] }),
    });
    expect(wrapper.findAll(".row")).toHaveLength(2);
    await wrapper.get(".filter-attention").trigger("click");
    const rows = wrapper.findAll(".row");
    expect(rows).toHaveLength(1);
    expect(rows[0]?.attributes("data-slug")).toBe("ps3");
  });

  it("rescans, then refreshes the library's Play buttons", async () => {
    const wrapper = await mountPage({ snes: answer() });
    const rescan = wrapper
      .findAll("button")
      .find((b) => b.text() === "settings.desktop-emulators-rescan");
    expect(rescan).toBeDefined();
    await rescan?.trigger("click");
    await flushPromises();
    expect(mocks.rescanEmulators).toHaveBeenCalled();
    expect(mocks.probe).toHaveBeenCalledWith(["snes"], { force: true });
  });

  it("tells the user when the shell cannot be read", async () => {
    mocks.fetchEmulatorOverview.mockResolvedValue(null);
    const store = storePlatforms();
    vi.spyOn(store, "fetchPlatforms").mockResolvedValue([]);
    const wrapper = mount(DesktopEmulators, {
      global: {
        stubs: { RTable, RSelect, RButton, RSegmentedControl, SettingsSection },
      },
    });
    await flushPromises();
    expect(wrapper.get("[role='alert']").text()).toBe(
      "settings.desktop-emulators-load-failed",
    );
  });

  it("renders nothing outside the desktop shell", async () => {
    mocks.canManage.value = false;
    const wrapper = await mountPage({ snes: answer() });
    expect(wrapper.find(".row").exists()).toBe(false);
  });
});
