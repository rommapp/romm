import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import storeAuth from "@/app/stores/auth";
import storeConfig from "@/app/stores/config";
import storeHeartbeat from "@/app/stores/heartbeat";
import FolderMappingsSection from "./FolderMappingsSection.vue";
import type { Row } from "./folderMappingRow";

const {
  getSupportedPlatforms,
  addPlatformBindConfig,
  deletePlatformBindConfig,
  addPlatformVersionConfig,
  deletePlatformVersionConfig,
  apiGet,
} = vi.hoisted(() => ({
  getSupportedPlatforms: vi.fn(),
  addPlatformBindConfig: vi.fn(),
  deletePlatformBindConfig: vi.fn(),
  addPlatformVersionConfig: vi.fn(),
  deletePlatformVersionConfig: vi.fn(),
  apiGet: vi.fn(),
}));

vi.mock("@/app/services/api", () => ({ default: { get: apiGet } }));
vi.mock("@/app/services/api/platform", () => ({
  default: { getSupportedPlatforms },
}));
vi.mock("@/app/services/api/config", () => ({
  default: {
    addPlatformBindConfig,
    deletePlatformBindConfig,
    addPlatformVersionConfig,
    deletePlatformVersionConfig,
  },
}));

vi.mock("vue-i18n");

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: vi.fn(), error: vi.fn() }),
}));
vi.mock("@/app/composables/usePlatformIconCache", () => ({
  prefetchPlatformIcons: vi.fn(),
}));

const N64 = { id: 1, slug: "n64", name: "Nintendo 64", display_name: "N64" };
const PS2 = { id: 2, slug: "ps2", name: "PlayStation 2", display_name: "PS2" };
const NGC = {
  id: 3,
  slug: "ngc",
  name: "Nintendo GameCube",
  display_name: "GameCube",
};

// Exposes the built rows and renders the Platform cell the edit actions hang off.
const RTableStub = {
  name: "RTable",
  props: ["items"],
  template:
    '<div><slot v-for="row in items" name="cell.platform" :row="row" /></div>',
};

async function mountWith(
  folders: string[],
  folderSlugs: Record<string, string> = {},
) {
  const heartbeat = storeHeartbeat();
  heartbeat.value.FILESYSTEM.FS_PLATFORMS = folders;
  heartbeat.value.FILESYSTEM.FS_PLATFORM_SLUGS = folderSlugs;
  vi.spyOn(heartbeat, "fetchHeartbeat").mockResolvedValue(heartbeat.value);

  const wrapper = mount(FolderMappingsSection, {
    global: {
      stubs: {
        RTable: RTableStub,
        RButton: true,
        RDialog: true,
        RIcon: true,
        RTextField: true,
        PlatformSelect: true,
        CachedPlatformIcon: true,
      },
    },
  });
  await flushPromises();

  return {
    wrapper,
    rows: wrapper.findComponent(RTableStub).props("items") as Row[],
  };
}

describe("FolderMappingsSection", () => {
  beforeEach(() => {
    getSupportedPlatforms.mockReset();
    getSupportedPlatforms.mockResolvedValue({ data: [N64, PS2] });
    addPlatformBindConfig.mockReset().mockResolvedValue(undefined);
    deletePlatformBindConfig.mockReset().mockResolvedValue(undefined);
    addPlatformVersionConfig.mockReset().mockResolvedValue(undefined);
    deletePlatformVersionConfig.mockReset().mockResolvedValue(undefined);
    // A refetch echoes the config back, so it neither clears nor changes it.
    apiGet.mockReset();
    apiGet.mockImplementation(() =>
      Promise.resolve({ data: { ...storeConfig().config } }),
    );

    storeAuth().user = { oauth_scopes: ["platforms.write"] } as never;
    storeConfig().config.CONFIG_FILE_WRITABLE = true;
  });

  // config.yml stores "Nintendo 64" under the key "nintendo 64".
  it("shows a binding written for a folder whose name is not lowercase", async () => {
    storeConfig().config.PLATFORMS_BINDING = { "nintendo 64": "n64" };

    const { rows } = await mountWith(["Nintendo 64"]);

    expect(rows).toEqual([
      {
        fsSlug: "Nintendo 64",
        slug: "n64",
        displayName: "N64",
        type: "alias",
      },
    ]);
  });

  it("shows a version written for a folder whose name is not lowercase", async () => {
    storeConfig().config.PLATFORMS_VERSIONS = { "playstation 2": "ps2" };

    const { rows } = await mountWith(["PlayStation 2"]);

    expect(rows[0]).toMatchObject({ slug: "ps2", type: "variant" });
  });

  it("marks a folder the backend resolves to a platform as auto-detected", async () => {
    const { rows } = await mountWith(["PS2"], { PS2: "ps2" });

    expect(rows[0]).toMatchObject({ slug: "ps2", type: "auto" });
  });

  it("marks a built-in alias folder as auto-detected", async () => {
    getSupportedPlatforms.mockResolvedValue({ data: [N64, PS2, NGC] });

    const { rows } = await mountWith(["gamecube", "unknown"], {
      gamecube: "ngc",
    });

    expect(rows).toEqual([
      {
        fsSlug: "gamecube",
        slug: "ngc",
        displayName: "GameCube",
        type: "auto",
      },
      {
        fsSlug: "unknown",
        slug: undefined,
        displayName: undefined,
        type: null,
      },
    ]);
  });

  // A bare add on a folder that already has a binding is a no-op server-side.
  it("replaces the binding when a mapped folder is pointed at another platform", async () => {
    storeConfig().config.PLATFORMS_BINDING = { "nintendo 64": "n64" };

    const { wrapper } = await mountWith(["Nintendo 64"]);
    wrapper
      .findComponent({ name: "FolderMappingPlatformCell" })
      .vm.$emit("select", "ps2");
    await flushPromises();

    expect(deletePlatformBindConfig).toHaveBeenCalledWith({
      fsSlug: "Nintendo 64",
    });
    expect(addPlatformBindConfig).toHaveBeenCalledWith({
      fsSlug: "Nintendo 64",
      slug: "ps2",
    });
  });
});
