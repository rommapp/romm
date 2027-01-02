import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ActionKey } from "@/__generated__";
import storeFormatConversions from "@/app/islands/conversion/store";
import type { DetailedRom, SimpleRom } from "@/app/stores/roms";
import {
  detailedRomFixture,
  romFileFixture,
  romFixture,
  romUserFixture,
} from "@/app/utils/rom.fixtures";
import { useGameActions } from "./index";

// Controllable stubs shared with the mocked modules below.
const push = vi.fn();
const confirmFn = vi.fn();
const startScan = vi.fn(() => true);
const snackbarInfo = vi.fn();
const snackbarError = vi.fn();
const probeFormatDownload = vi.fn();
const downloadRom = vi.fn();
const confirmProtectedLaunch = { value: true };
const canPlayEJS = { value: true };
const canPlayJsDos = { value: false };
const canPlayPico8 = { value: false };
const canPlayEasyRpg = { value: false };
const canPlayParchment = { value: false };
const canPlayRuffle = { value: false };
const canPlayInApp = { value: false };
const streamContainer = { value: null as object | null };
const joinableSession = {
  value: null as { host_username: string | null; container?: string } | null,
};
const grantedActions: { value: Set<ActionKey> | null } = { value: null };
const { clipboardCopy, emitterEmit } = vi.hoisted(() => ({
  clipboardCopy: vi.fn(),
  emitterEmit: vi.fn(),
}));

vi.mock("vue", async (importOriginal) => ({
  ...(await importOriginal<typeof import("vue")>()),
  inject: () => ({ emit: emitterEmit }),
}));
vi.mock("vue-i18n");
vi.mock("vue-router", () => ({
  useRouter: () => ({ push }),
}));
vi.mock("@/app/composables/useFavoriteToggle", () => ({
  useFavoriteToggle: () => ({
    isFavorite: () => false,
    toggleFavorite: vi.fn(),
  }),
}));
vi.mock("@/app/composables/useUISettings", () => ({
  useUISettings: () => ({ confirmProtectedLaunch }),
}));
vi.mock("@/app/services/api/rom", () => ({
  default: {
    updateUserRomProps: vi.fn(),
    probeFormatDownload: (href: string) => probeFormatDownload(href),
    downloadRom: (opts: unknown) => downloadRom(opts),
  },
}));

const authScopes: string[] = [];
const authUser = { value: { id: 1 } };
const deviceInstall = {
  ENABLED: true,
  EXCLUDED_PLATFORM_SLUGS: ["win"] as string[],
};
const converto = { ENABLED: true };
const convertoConfig = { download_conversion_enabled: true };

vi.mock("@/app/stores/auth", () => ({
  default: () => ({ scopes: authScopes, user: authUser.value }),
}));
vi.mock("@/app/stores/config", () => ({
  default: () => ({ config: { CONVERTO: convertoConfig } }),
}));
vi.mock("@/app/stores/heartbeat", () => ({
  default: () => ({
    value: { CONVERTO: converto, DEVICE_INSTALL: deviceInstall },
  }),
}));
vi.mock("@/app/stores/roms", () => ({
  default: () => ({ update: vi.fn(), removeFromContinuePlaying: vi.fn() }),
}));
vi.mock("@/app/islands/streaming/store", () => ({
  useStreamingStore: () => ({
    containerForPlatform: () => streamContainer.value,
    containerLabelForPlatform: () => {
      const c = streamContainer.value as {
        label?: string;
        emulator?: string;
      } | null;
      return c ? c.label || c.emulator || null : null;
    },
    joinableForRom: () => joinableSession.value,
    fetchJoinableSessions: vi.fn(),
  }),
}));
vi.mock("@/app/utils", async (importOriginal) => {
  const utils = await importOriginal<typeof import("@/app/utils")>();
  return {
    getDownloadLink: vi.fn(
      () => "http://romm.local/api/roms/1/content/game.zip",
    ),
    getDownloadPath: vi.fn(() => "/api/roms/1/content/game.chd?format=iso"),
    getSoleRomFile: utils.getSoleRomFile,
    is3DSCartridgeImage: utils.is3DSCartridgeImage,
    isDetailedRom: utils.isDetailedRom,
    isNintendoDSRom: utils.isNintendoDSRom,
  };
});
vi.mock("@/app/composables/useCan", () => ({
  useCan: (action: ActionKey) => ({
    get value() {
      return grantedActions.value?.has(action) ?? true;
    },
  }),
}));
vi.mock("@/app/composables/useCanPlay", () => ({
  // Mirrors the real composable: streaming needs both a container for the
  // platform and a file behind the rom.
  useCanPlay: (getRom: () => SimpleRom | null | undefined) => ({
    canPlayEJS,
    canPlayJsDos,
    canPlayPico8,
    canPlayEasyRpg,
    canPlayParchment,
    canPlayRuffle,
    canPlayInApp,
    canReachStream: {
      // `watch` only accepts a ref, so the mock says it is one.
      __v_isRef: true,
      get value() {
        return (
          Boolean(getRom()?.has_file_on_disk) && streamContainer.value !== null
        );
      },
    },
    canPlayStream: {
      get value() {
        return (
          Boolean(getRom()?.has_file_on_disk) &&
          streamContainer.value !== null &&
          (grantedActions.value?.has("stream.start") ?? true)
        );
      },
    },
  }),
}));
vi.mock("@/app/composables/useClipboard", () => ({
  useClipboard: () => ({ copy: clipboardCopy }),
}));
vi.mock("@/app/composables/useConfirm", () => ({
  useConfirm: () => confirmFn,
}));
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({
    syncCachedRom: vi.fn(),
    applyRomWrite: vi.fn(),
    refreshAfterUserStateChange: vi.fn(),
    refreshIfOrderedBy: vi.fn(),
  }),
}));
vi.mock("@/app/composables/useScanTrigger", () => ({
  useScanTrigger: () => ({ startScan }),
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({
    success: vi.fn(),
    error: snackbarError,
    info: snackbarInfo,
  }),
}));
vi.mock("@/app/composables/useViewTransition", () => ({
  useViewTransition: () => ({
    morphTransition: (_opts: unknown, cb: () => void) => cb(),
  }),
}));

function romWithStatus(
  status: SimpleRom["rom_user"]["status"] = null,
): SimpleRom {
  return romFixture({
    name: "Chrono Trigger",
    fs_name_no_ext: "Chrono Trigger",
    platform_slug: "snes",
    has_file_on_disk: true,
    rom_user: romUserFixture({ status }),
  });
}

beforeEach(() => {
  probeFormatDownload.mockReset();
  downloadRom.mockReset();
  clipboardCopy.mockReset();
  emitterEmit.mockReset();
  confirmProtectedLaunch.value = true;
  canPlayEJS.value = true;
  canPlayJsDos.value = false;
  canPlayPico8.value = false;
  canPlayEasyRpg.value = false;
  canPlayParchment.value = false;
  canPlayRuffle.value = false;
  canPlayInApp.value = false;
  streamContainer.value = null;
  joinableSession.value = null;
  grantedActions.value = null;
  authScopes.splice(0, authScopes.length);
  deviceInstall.ENABLED = true;
});

describe("useGameActions.canInstallOnDevice", () => {
  beforeEach(() => {
    authScopes.push("devices.read", "devices.write", "roms.read");
  });

  it("offers the install for a rom with files on an allowed platform", () => {
    const actions = useGameActions(() => romWithStatus());

    expect(actions.canInstallOnDevice.value).toBe(true);
  });

  it("hides it for an excluded platform", () => {
    const rom = { ...romWithStatus(), platform_slug: "win" };
    const actions = useGameActions(() => rom);

    expect(actions.canInstallOnDevice.value).toBe(false);
  });

  it("hides it while the server has the feature off", () => {
    deviceInstall.ENABLED = false;
    const actions = useGameActions(() => romWithStatus());

    expect(actions.canInstallOnDevice.value).toBe(false);
  });

  it("hides it from a caller without the devices.write scope", () => {
    authScopes.splice(0, authScopes.length, "devices.read", "roms.read");
    const actions = useGameActions(() => romWithStatus());

    expect(actions.canInstallOnDevice.value).toBe(false);
  });

  it("hides it from a caller without the devices.read scope", () => {
    authScopes.splice(0, authScopes.length, "devices.write", "roms.read");
    const actions = useGameActions(() => romWithStatus());

    expect(actions.canInstallOnDevice.value).toBe(false);
  });
});

describe("useGameActions: Open in Steam", () => {
  let opened: string[];

  beforeEach(() => {
    opened = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      opened.push(this.href);
    });
  });

  it("launches the matched app through the Steam client", async () => {
    const actions = useGameActions(() => romFixture({ steam_id: 220 }));

    expect(actions.canOpenInSteam.value).toBe(true);
    await actions.openInSteam();
    expect(confirmFn).not.toHaveBeenCalled();
    expect(opened).toEqual(["steam://run/220"]);
  });

  it.each([null, 0, -5, 1.5])(
    "offers nothing for steam_id %s",
    async (steamId) => {
      const actions = useGameActions(() => romFixture({ steam_id: steamId }));

      expect(actions.canOpenInSteam.value).toBe(false);
      await actions.openInSteam();
      expect(opened).toEqual([]);
    },
  );

  it("asks before launching a shelved game and aborts on cancel", async () => {
    confirmFn.mockResolvedValue(false);
    const actions = useGameActions(() => ({
      ...romWithStatus("retired"),
      steam_id: 220,
    }));

    await actions.openInSteam();
    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(opened).toEqual([]);
  });

  it("launches a shelved game once the user confirms", async () => {
    confirmFn.mockResolvedValue(true);
    const actions = useGameActions(() => ({
      ...romWithStatus("never_playing"),
      steam_id: 220,
    }));

    await actions.openInSteam();
    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(opened).toEqual(["steam://run/220"]);
  });
});

describe("useGameActions: Play in an installed app", () => {
  let opened: string[];

  beforeEach(() => {
    canPlayInApp.value = true;
    opened = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      opened.push(this.href);
    });
  });

  it("hands the rom to the app", async () => {
    await useGameActions(() => romFixture({ id: 123 })).playInApp();
    expect(opened).toEqual(["romm://play/123"]);
  });

  it("does nothing when the app route is unavailable", async () => {
    canPlayInApp.value = false;
    await useGameActions(() => romFixture()).playInApp();
    expect(opened).toEqual([]);
  });

  it("asks before launching a shelved game and aborts on cancel", async () => {
    confirmFn.mockResolvedValue(false);
    await useGameActions(() => romWithStatus("retired")).playInApp();
    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(opened).toEqual([]);
  });
});

describe("useGameActions: Open in Flashpoint", () => {
  const flashpointId = "0123abcd-4567-89ef-0123-456789abcdef";
  let opened: string[];

  beforeEach(() => {
    opened = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      opened.push(this.href);
    });
  });

  it("asks before launching a shelved game and aborts on cancel", async () => {
    confirmFn.mockResolvedValue(false);
    const actions = useGameActions(() => ({
      ...romWithStatus("retired"),
      flashpoint_id: flashpointId,
    }));

    await actions.openInFlashpoint();
    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(opened).toEqual([]);
  });

  it("launches a shelved game once the user confirms", async () => {
    confirmFn.mockResolvedValue(true);
    const actions = useGameActions(() => ({
      ...romWithStatus("never_playing"),
      flashpoint_id: flashpointId,
    }));

    await actions.openInFlashpoint();
    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(opened).toEqual([`flashpoint://${flashpointId}`]);
  });
});

describe("useGameActions.joinStream", () => {
  beforeEach(() => {
    streamContainer.value = { host: "http://stream" };
    joinableSession.value = {
      host_username: "ada",
      container: "http://box:8000",
    };
  });

  it("does not navigate until the user confirms", async () => {
    confirmFn.mockResolvedValue(false);
    const actions = useGameActions(() => romWithStatus());

    await actions.joinStream();

    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(push).not.toHaveBeenCalled();
  });

  it("navigates with the join intent once confirmed", async () => {
    confirmFn.mockResolvedValue(true);
    const actions = useGameActions(() => romWithStatus());

    await actions.joinStream();

    // The joinable row names the container, and a pool needs it: the stream
    // view would otherwise walk the pool and could land on another session.
    expect(push).toHaveBeenCalledWith(
      "/rom/1/stream?join=1&container=http%3A%2F%2Fbox%3A8000",
    );
  });

  it("names the host in the confirmation", async () => {
    confirmFn.mockResolvedValue(false);
    const actions = useGameActions(() => romWithStatus());

    await actions.joinStream();

    expect(confirmFn.mock.calls[0]![0].title).toBe(
      'rom.confirm-join-title-of:{"user":"ada"}',
    );
  });

  it("falls back to an unnamed prompt when the host is unknown", async () => {
    joinableSession.value = { host_username: null };
    confirmFn.mockResolvedValue(false);
    const actions = useGameActions(() => romWithStatus());

    await actions.joinStream();

    expect(confirmFn.mock.calls[0]![0].title).toBe("rom.confirm-join-title");
  });

  it("asks nothing when there is no session to join", async () => {
    joinableSession.value = null;
    const actions = useGameActions(() => romWithStatus());

    await actions.joinStream();

    expect(confirmFn).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });
});

describe("useGameActions — stream and join action labels", () => {
  // Both the action button and the overflow menu render these verbatim, so the
  // fallback rule is tested once here rather than in each surface.
  it("names the container a stream would run on", () => {
    streamContainer.value = { label: "Dreamcast box", emulator: "flycast" };
    const actions = useGameActions(() => romWithStatus());

    expect(actions.streamActionLabel.value).toBe(
      'rom.stream-on:{"container":"Dreamcast box"}',
    );
  });

  it("says only 'stream' when no container is configured", () => {
    streamContainer.value = null;
    const actions = useGameActions(() => romWithStatus());

    expect(actions.streamActionLabel.value).toBe("rom.stream");
  });

  it("names the host of a session that advertises one", () => {
    streamContainer.value = { host: "http://stream" };
    joinableSession.value = { host_username: "ada" };
    const actions = useGameActions(() => romWithStatus());

    expect(actions.joinActionLabel.value).toBe(
      'rom.join-session-of:{"user":"ada"}',
    );
  });

  it("falls back to the plain join label when the host is unknown", () => {
    streamContainer.value = { host: "http://stream" };
    joinableSession.value = { host_username: null };
    const actions = useGameActions(() => romWithStatus());

    expect(actions.joinActionLabel.value).toBe("rom.join-session");
  });
});

describe("useGameActions.play — launch confirmation", () => {
  it("launches a normal game without confirming", async () => {
    const actions = useGameActions(() => romWithStatus(null));
    await actions.play();
    expect(confirmFn).not.toHaveBeenCalled();
    expect(push).toHaveBeenCalledWith("/rom/1/ejs");
  });

  it.each(["retired", "never_playing"] as const)(
    "asks before launching a %s game and aborts on cancel",
    async (status) => {
      confirmFn.mockResolvedValue(false);
      const actions = useGameActions(() => romWithStatus(status));
      await actions.play();
      expect(confirmFn).toHaveBeenCalledTimes(1);
      expect(push).not.toHaveBeenCalled();
    },
  );

  it("launches a shelved game once the user confirms", async () => {
    confirmFn.mockResolvedValue(true);
    const actions = useGameActions(() => romWithStatus("retired"));
    await actions.play();
    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(push).toHaveBeenCalledWith("/rom/1/ejs");
  });

  it("skips the prompt when the preference is disabled", async () => {
    confirmProtectedLaunch.value = false;
    const actions = useGameActions(() => romWithStatus("never_playing"));
    await actions.play();
    expect(confirmFn).not.toHaveBeenCalled();
    expect(push).toHaveBeenCalledWith("/rom/1/ejs");
  });

  it("prefers streaming over EmulatorJS", async () => {
    streamContainer.value = {};
    const actions = useGameActions(() => romWithStatus());

    await actions.play();

    expect(push).toHaveBeenCalledWith("/rom/1/stream");
  });

  it("goes to EmulatorJS when asked for the local player, stream or not", async () => {
    // The whole point of the two buttons: a platform both can run must still
    // be reachable in the browser.
    streamContainer.value = {};
    const actions = useGameActions(() => romWithStatus());

    await actions.play("local");

    expect(push).toHaveBeenCalledWith("/rom/1/ejs");
  });

  it("goes to the stream when asked for it", async () => {
    streamContainer.value = {};
    const actions = useGameActions(() => romWithStatus());

    await actions.play("stream");

    expect(push).toHaveBeenCalledWith("/rom/1/stream");
  });

  it("launches nothing when the asked-for player cannot run it", async () => {
    const actions = useGameActions(() => romWithStatus());

    await actions.play("stream");

    expect(push).not.toHaveBeenCalled();
  });

  it("still confirms a shelved game whichever player is asked for", async () => {
    confirmFn.mockResolvedValue(false);
    streamContainer.value = {};
    const actions = useGameActions(() => romWithStatus("retired"));

    await actions.play("stream");

    expect(confirmFn).toHaveBeenCalledTimes(1);
    expect(push).not.toHaveBeenCalled();
  });

  it("goes to Ruffle for a Flash rom", async () => {
    canPlayEJS.value = false;
    canPlayRuffle.value = true;
    const actions = useGameActions(() => romWithStatus());

    await actions.play();

    expect(push).toHaveBeenCalledWith("/rom/1/ruffle");
  });

  it("goes to PICO-8 for a cartridge", async () => {
    canPlayEJS.value = false;
    canPlayPico8.value = true;
    const actions = useGameActions(() => romWithStatus());

    await actions.play();

    expect(push).toHaveBeenCalledWith("/rom/1/pico8");
  });

  it("goes to EasyRPG for an RPG Maker game", async () => {
    canPlayEJS.value = false;
    canPlayEasyRpg.value = true;
    const actions = useGameActions(() => romWithStatus());

    await actions.play();

    expect(push).toHaveBeenCalledWith("/rom/1/easyrpg");
  });

  it("goes to Parchment for interactive fiction", async () => {
    canPlayEJS.value = false;
    canPlayParchment.value = true;
    const actions = useGameActions(() => romWithStatus());

    await actions.play();

    expect(push).toHaveBeenCalledWith("/rom/1/parchment");
  });

  it("prefers js-dos over EmulatorJS for its platforms", async () => {
    canPlayJsDos.value = true;
    const actions = useGameActions(() => romWithStatus());

    await actions.play();

    expect(push).toHaveBeenCalledWith("/rom/1/jsdos");
  });

  it("offers the Play button only where a browser core can run the game", () => {
    expect(useGameActions(() => romWithStatus()).canPlayInBrowser.value).toBe(
      true,
    );
    canPlayEJS.value = false;
    expect(useGameActions(() => romWithStatus()).canPlayInBrowser.value).toBe(
      false,
    );
  });

  it("offers neither streaming nor download without a file behind the rom", () => {
    streamContainer.value = {};
    const fileless = { ...romWithStatus(), has_file_on_disk: false };
    const actions = useGameActions(() => fileless);

    expect(actions.canPlayStream.value).toBe(false);
    expect(actions.canDownload.value).toBe(false);
  });

  it("still offers Join without the grant to start a stream", () => {
    grantedActions.value = new Set<ActionKey>(["rom.view"]);
    streamContainer.value = { host: "http://stream" };
    joinableSession.value = { host_username: "ada" };
    const actions = useGameActions(() => romWithStatus());

    expect(actions.canPlayStream.value).toBe(false);
    expect(actions.canJoinStream.value).toBe(true);
    expect(actions.playPath("stream")).toBeNull();
  });
});

describe("useGameActions.needsLaunchConfirm", () => {
  it.each(["retired", "never_playing"] as const)(
    "asks before launching a %s game",
    (status) => {
      expect(
        useGameActions(() => romWithStatus(status)).needsLaunchConfirm.value,
      ).toBe(true);
    },
  );

  it("asks nothing for a game that is not shelved", () => {
    expect(useGameActions(() => romWithStatus()).needsLaunchConfirm.value).toBe(
      false,
    );
  });

  it("asks nothing when the preference is disabled", () => {
    confirmProtectedLaunch.value = false;
    expect(
      useGameActions(() => romWithStatus("retired")).needsLaunchConfirm.value,
    ).toBe(false);
  });
});

describe("useGameActions.playPath", () => {
  it("points the local launch at EmulatorJS", () => {
    const actions = useGameActions(() => romWithStatus());

    expect(actions.playPath("local")).toBe("/rom/1/ejs");
    expect(actions.playPath()).toBe("/rom/1/ejs");
  });

  it("prefers the stream only when nobody asked for the local player", () => {
    streamContainer.value = {};
    const actions = useGameActions(() => romWithStatus());

    expect(actions.playPath()).toBe("/rom/1/stream");
    expect(actions.playPath("stream")).toBe("/rom/1/stream");
    expect(actions.playPath("local")).toBe("/rom/1/ejs");
  });

  it("has nowhere to go when the asked-for player cannot run the rom", () => {
    const actions = useGameActions(() => romWithStatus());

    expect(actions.playPath("stream")).toBeNull();
  });

  it("orders the in-browser players the way play() launches them", () => {
    const actions = useGameActions(() => romWithStatus());

    canPlayJsDos.value = true;
    expect(actions.playPath("local")).toBe("/rom/1/jsdos");

    canPlayJsDos.value = false;
    canPlayEJS.value = false;
    canPlayPico8.value = true;
    canPlayRuffle.value = true;
    expect(actions.playPath("local")).toBe("/rom/1/pico8");

    canPlayPico8.value = false;
    canPlayEasyRpg.value = true;
    expect(actions.playPath("local")).toBe("/rom/1/easyrpg");

    canPlayEasyRpg.value = false;
    canPlayParchment.value = true;
    expect(actions.playPath("local")).toBe("/rom/1/parchment");

    canPlayParchment.value = false;
    expect(actions.playPath("local")).toBe("/rom/1/ruffle");
  });

  it("resolves nothing without a rom", () => {
    const actions = useGameActions(() => null);

    expect(actions.playPath()).toBeNull();
  });
});

describe("useGameActions — write/destructive gates", () => {
  it("exposes every write action when the grants allow it", () => {
    const actions = useGameActions(() => romWithStatus());
    expect(actions.canEdit.value).toBe(true);
    expect(actions.canDelete.value).toBe(true);
    expect(actions.canMatch.value).toBe(true);
    expect(actions.canRefresh.value).toBe(true);
  });

  it("denies them for a read-only user", () => {
    grantedActions.value = new Set<ActionKey>([
      "rom.view",
      "rom.play",
      "rom.download",
      "rom.favorite",
    ]);
    const actions = useGameActions(() => romWithStatus());
    expect(actions.canEdit.value).toBe(false);
    expect(actions.canDelete.value).toBe(false);
    expect(actions.canMatch.value).toBe(false);
    expect(actions.canRefresh.value).toBe(false);
  });

  it("hides delete when only the write grants are held", () => {
    grantedActions.value = new Set<ActionKey>([
      "rom.edit",
      "rom.match",
      "rom.refresh",
    ]);
    const actions = useGameActions(() => romWithStatus());
    expect(actions.canEdit.value).toBe(true);
    expect(actions.canDelete.value).toBe(false);
  });

  // A bare DELETE grant projects to no scope, so `POST /roms/delete` (which
  // gates on ROMS_WRITE) would 403, so the menu must not offer it.
  it("hides delete when the delete grant is held without the write grant", () => {
    grantedActions.value = new Set<ActionKey>(["rom.view", "rom.delete"]);
    const actions = useGameActions(() => romWithStatus());
    expect(actions.canDelete.value).toBe(false);
  });

  it("shows delete when both the delete and write grants are held", () => {
    grantedActions.value = new Set<ActionKey>(["rom.delete", "rom.edit"]);
    const actions = useGameActions(() => romWithStatus());
    expect(actions.canDelete.value).toBe(true);
  });
});

describe("useGameActions.refreshFiles", () => {
  it("refreshes the rom files without any provider", () => {
    const rom = { ...romWithStatus(null), platform_id: 7 };
    const actions = useGameActions(() => rom);

    actions.refreshFiles();

    expect(startScan).toHaveBeenCalledWith([
      { platforms: [7], roms_ids: [1], type: "quick", apis: [] },
    ]);
    expect(snackbarInfo).toHaveBeenCalledWith(
      'rom.refreshing-files:{"name":"Chrono Trigger"}',
      expect.anything(),
    );
  });

  it("stays quiet when a scan is already running", () => {
    startScan.mockReturnValueOnce(false);
    const actions = useGameActions(() => romWithStatus(null));

    actions.refreshFiles();

    expect(snackbarInfo).not.toHaveBeenCalled();
  });
});

describe("useGameActions.downloadAs", () => {
  function pspRom(
    files: { id: number; file_name: string }[],
    downloadFormats = ["cso", "iso", "zso"],
  ): DetailedRom {
    return detailedRomFixture({
      platform_slug: "psp",
      has_file_on_disk: true,
      files: files.map((file) => romFileFixture(file)),
      download_formats: downloadFormats,
    });
  }

  it("offers the formats the detailed rom lists", () => {
    const rom = pspRom([{ id: 1, file_name: "Game.CHD" }]);
    expect(useGameActions(() => rom).downloadFormats.value).toEqual([
      "cso",
      "iso",
      "zso",
    ]);
  });

  it("offers nothing for a rom without the list or without a file", () => {
    const simple = romFixture({ platform_slug: "psp", has_file_on_disk: true });
    expect(useGameActions(() => simple).downloadFormats.value).toEqual([]);

    const missing = { ...pspRom([]), has_file_on_disk: false };
    expect(useGameActions(() => missing).downloadFormats.value).toEqual([]);
  });

  it("downloads straight away when the format can be served", async () => {
    probeFormatDownload.mockResolvedValue({
      status: 206,
      retryAfterSeconds: null,
    });
    const rom = pspRom([{ id: 7, file_name: "game.chd" }]);
    const addConversion = vi.spyOn(storeFormatConversions(), "add");

    await useGameActions(() => rom).downloadAs("iso");

    expect(downloadRom).toHaveBeenCalledWith({
      rom,
      fileIDs: [7],
      format: "iso",
    });
    expect(snackbarInfo).not.toHaveBeenCalled();
    expect(addConversion).not.toHaveBeenCalled();
  });

  it("polls while it converts, then downloads", async () => {
    vi.useFakeTimers();
    probeFormatDownload
      .mockResolvedValueOnce({ status: 202, retryAfterSeconds: 5 })
      .mockResolvedValueOnce({ status: 206, retryAfterSeconds: null });
    const rom = pspRom([{ id: 7, file_name: "game.chd" }]);

    const conversions = storeFormatConversions();

    const pending = useGameActions(() => rom).downloadAs("iso");
    await vi.advanceTimersByTimeAsync(0);
    expect(conversions.conversions).toEqual([
      expect.objectContaining({
        romId: rom.id,
        romName: "Game",
        format: "ISO",
      }),
    ]);
    await vi.advanceTimersByTimeAsync(5000);
    await pending;

    expect(conversions.conversions).toEqual([]);
    expect(snackbarInfo).toHaveBeenCalledWith(
      'rom.download-as-preparing:{"format":"ISO"}',
    );
    expect(probeFormatDownload).toHaveBeenCalledTimes(2);
    expect(downloadRom).toHaveBeenCalledOnce();
  });

  it("reports a format the server refuses", async () => {
    probeFormatDownload.mockResolvedValue({
      status: 406,
      retryAfterSeconds: null,
    });
    const rom = pspRom([{ id: 7, file_name: "game.chd" }]);

    await useGameActions(() => rom).downloadAs("iso");

    expect(downloadRom).not.toHaveBeenCalled();
    expect(snackbarError).toHaveBeenCalledWith(
      'rom.download-as-unavailable:{"format":"ISO"}',
      {
        persist: { body: "Game", link: "/rom/1" },
      },
    );
  });

  it("ignores a second click while the first is still waiting", async () => {
    vi.useFakeTimers();
    probeFormatDownload
      .mockResolvedValueOnce({ status: 202, retryAfterSeconds: 5 })
      .mockResolvedValueOnce({ status: 206, retryAfterSeconds: null });
    const rom = pspRom([{ id: 7, file_name: "game.chd" }]);
    const actions = useGameActions(() => rom);

    const first = actions.downloadAs("iso");
    await actions.downloadAs("iso");
    await vi.advanceTimersByTimeAsync(5000);
    await first;

    expect(probeFormatDownload).toHaveBeenCalledTimes(2);
    expect(downloadRom).toHaveBeenCalledOnce();
  });
});

describe("useGameActions.copyDownloadLink", () => {
  const LINK = "http://romm.local/api/roms/1/content/game.zip";

  it("copies the download link with a success toast", async () => {
    await useGameActions(() => romWithStatus()).copyDownloadLink();

    expect(clipboardCopy).toHaveBeenCalledWith(
      LINK,
      expect.objectContaining({
        successMessage: "rom.snackbar-download-link-copied",
      }),
    );
  });

  it("opens the manual-copy dialog when the copy fails", async () => {
    clipboardCopy.mockImplementation(
      (_text: string, opts: { fallback?: () => void }) => {
        opts.fallback?.();
        return Promise.resolve(false);
      },
    );

    await useGameActions(() => romWithStatus()).copyDownloadLink();

    expect(emitterEmit).toHaveBeenCalledWith(
      "showCopyDownloadLinkDialog",
      LINK,
    );
  });
});

describe("useGameActions.canShareQR", () => {
  beforeEach(() => {
    authUser.value = { id: 1 };
    converto.ENABLED = true;
    convertoConfig.download_conversion_enabled = true;
  });

  function galleryRom(extension: string, platformSlug = "3ds"): SimpleRom {
    return romFixture({
      platform_slug: platformSlug,
      fs_name: `Game.${extension}`,
      fs_extension: extension,
      has_file_on_disk: true,
    });
  }

  function detailedRom(
    extension: string,
    downloadFormats: string[],
  ): DetailedRom {
    return detailedRomFixture({
      ...galleryRom(extension),
      files: [romFileFixture({ id: 7, file_name: `Game.${extension}` })],
      download_formats: downloadFormats,
    });
  }

  function shownFor(rom: SimpleRom): boolean {
    return useGameActions(() => rom).canShareQR.value;
  }

  function zippedThreeDs(
    downloadFormats: string[],
    hasFileOnDisk = true,
  ): DetailedRom {
    return detailedRomFixture({
      platform_slug: "3ds",
      fs_name: "Game.zip",
      fs_extension: "zip",
      has_file_on_disk: hasFileOnDisk,
      files: [romFileFixture({ id: 7, file_name: "Game.zip" })],
      download_formats: downloadFormats,
    });
  }

  it("offers the QR code when the rom can be served as a CIA", () => {
    const rom = zippedThreeDs(["cia", "z3ds"]);
    expect(useGameActions(() => rom).canShareQR.value).toBe(true);
  });

  it("hides it when the rom lists no CIA", () => {
    const rom = zippedThreeDs([]);
    expect(useGameActions(() => rom).canShareQR.value).toBe(false);
  });

  it("hides it when the rom has no file on disk", () => {
    const rom = zippedThreeDs(["cia", "z3ds"], false);
    expect(useGameActions(() => rom).canShareQR.value).toBe(false);
  });

  it.each(["3ds", "cci", "CCI"])(
    "follows the listed formats for a detailed .%s",
    (extension) => {
      expect(shownFor(detailedRom(extension, ["cia", "z3ds"]))).toBe(true);
      expect(shownFor(detailedRom(extension, []))).toBe(false);
    },
  );

  it.each(["3ds", "cci"])(
    "hides it for a detailed .%s while rom-converto is unavailable",
    (extension) => {
      converto.ENABLED = false;
      expect(shownFor(detailedRom(extension, ["cia", "z3ds"]))).toBe(false);
    },
  );

  it.each(["3ds", "cci", "CCI", "decrypted.cci"])(
    "offers it for a gallery .%s while conversion is set up",
    (extension) => {
      expect(shownFor(galleryRom(extension))).toBe(true);
    },
  );

  it.each(["3ds", "cci"])(
    "hides it for a gallery .%s while conversion is off",
    (extension) => {
      converto.ENABLED = false;
      expect(shownFor(galleryRom(extension))).toBe(false);

      converto.ENABLED = true;
      convertoConfig.download_conversion_enabled = false;
      expect(shownFor(galleryRom(extension))).toBe(false);
    },
  );

  it("hides it for a gallery .cci from a kiosk visitor, who can't convert", () => {
    authUser.value = { id: -1 };
    expect(shownFor(galleryRom("cci"))).toBe(false);
  });

  it("hides it for a gallery .3ds on a platform without conversions", () => {
    expect(shownFor(galleryRom("3ds", "new-nintendo-3ds"))).toBe(false);
  });

  it("hides it for a gallery folder named like a cartridge image", () => {
    const folder = { ...galleryRom("3ds"), has_multiple_files: true };
    expect(shownFor(folder)).toBe(false);
  });

  it("keeps it for a folder named like a cartridge image that holds a .cia", () => {
    const rom = {
      ...detailedRom("3ds", []),
      has_multiple_files: true,
      files: [
        romFileFixture({ id: 7, file_name: "Game.3ds" }),
        romFileFixture({ id: 8, file_name: "Update.cia" }),
      ],
    };
    expect(shownFor(rom)).toBe(true);
  });

  it("hides it for a folder that only holds a .3ds", () => {
    const rom = detailedRomFixture({
      platform_slug: "3ds",
      fs_name: "Game",
      fs_extension: "",
      has_file_on_disk: true,
      files: [
        romFileFixture({ id: 7, file_name: "Game.3ds" }),
        romFileFixture({ id: 8, file_name: "manual.pdf" }),
      ],
      download_formats: [],
    });
    expect(shownFor(rom)).toBe(false);
  });

  it.each(["cia", "nds", "dsi"])(
    "keeps it for a .%s, which needs no conversion",
    (extension) => {
      converto.ENABLED = false;
      convertoConfig.download_conversion_enabled = false;
      expect(shownFor(galleryRom(extension))).toBe(true);
      expect(shownFor(detailedRom(extension, []))).toBe(true);
    },
  );
});
