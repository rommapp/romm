import { zipSync } from "fflate";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  axisSkippedZero,
  buildStateFormData,
  captureScreenshot,
  dumpSaveFile,
  heldFor,
  createSaveSyncTracker,
  bootEmulatorJSSave,
  installEJSDefaultOptionsTrap,
  installNetplayHostAudioTap,
  loadEmulatorJSSave,
  patchNetplaySocketIo,
  pollSaveFiles,
  resolveScreenshot,
  SAVE_SYNC_MAX_WAIT_MS,
  SAVE_SYNC_QUIET_MS,
  writeArrayBuffersAsBytes,
} from "./emulatorJSRuntime";
import { adaptPpssppSaves } from "./ppssppSaves";

const STORAGE_KEY = "ejs-7-n64-Test Game-settings";

// Mimics the upstream EmulatorJS 4.2.3 instance closely enough to exercise
// the two buggy code paths the trap patches: preGetSetting short-circuiting
// to the saved-settings object, and getCoreSettings returning "" when
// localStorage holds no saved entry.
/* eslint-disable @typescript-eslint/no-explicit-any */
function makeEmulator(defaultOptions: Record<string, unknown>): any {
  return {
    config: { defaultOptions, gameId: 7 },
    supportsWebgl2: true,
    rewindEnabled: false,
    videoRotation: undefined,
    webgl2Enabled: null,
    started: false,
    menuOptionChanged: vi.fn(),
    getLocalStorageKey() {
      return STORAGE_KEY;
    },
    preGetSetting(setting: string) {
      const raw = localStorage.getItem(this.getLocalStorageKey());
      try {
        const coreSpecific = raw ? JSON.parse(raw) : null;
        if (coreSpecific && coreSpecific.settings) {
          return coreSpecific.settings[setting];
        }
      } catch {
        // fall through, same as upstream
      }
      if (this.config.defaultOptions && this.config.defaultOptions[setting]) {
        return this.config.defaultOptions[setting];
      }
      return null;
    },
    getCoreSettings() {
      const raw = localStorage.getItem(this.getLocalStorageKey());
      if (raw) {
        const coreSpecific = JSON.parse(raw);
        let rv = "";
        for (const k in coreSpecific.settings) {
          rv += `${k} = "${coreSpecific.settings[k]}"\n`;
        }
        return rv;
      }
      return "";
    },
  };
}
/* eslint-enable @typescript-eslint/no-explicit-any */

function saveSettings(settings: Record<string, unknown>) {
  localStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({ controlSettings: {}, settings, cheats: [] }),
  );
}

describe("patchNetplaySocketIo", () => {
  afterEach(() => {
    delete window.io;
  });

  it("connects netplay over websocket on the mounted path", () => {
    const io = vi.fn();
    window.io = io;
    patchNetplaySocketIo();

    window.io("https://romm.example", { transports: ["polling", "websocket"] });

    expect(io).toHaveBeenCalledWith("https://romm.example", {
      path: "/netplay/socket.io",
      transports: ["websocket"],
    });
  });

  it("wraps the global only once", () => {
    const io = vi.fn();
    window.io = io;
    patchNetplaySocketIo();
    patchNetplaySocketIo();

    window.io("https://romm.example");

    expect(io).toHaveBeenCalledTimes(1);
  });
});

describe("writeArrayBuffersAsBytes", () => {
  // Stands in for EmulatorJS 4.2.3's window.EJS_GameManager class.
  function installGameManager() {
    const writeFile = vi.fn();
    class GameManager {
      writeFile(path: string, data: unknown) {
        writeFile(path, data);
      }
    }
    window.EJS_GameManager = GameManager;
    return { writeFile, gameManager: new GameManager() };
  }

  afterEach(() => {
    delete window.EJS_GameManager;
  });

  it("writes an ArrayBuffer to the FS as bytes", () => {
    const { writeFile, gameManager } = installGameManager();
    writeArrayBuffersAsBytes();

    gameManager.writeFile(
      "/neogeo.zip",
      Uint8Array.from([0x50, 0x4b, 0x03, 0x04]).buffer,
    );

    expect(writeFile).toHaveBeenCalledWith(
      "/neogeo.zip",
      Uint8Array.from([0x50, 0x4b, 0x03, 0x04]),
    );
  });

  it.each(["retroarch.cfg contents", Uint8Array.from([1, 2])])(
    "passes %j through untouched",
    (data) => {
      const { writeFile, gameManager } = installGameManager();
      writeArrayBuffersAsBytes();

      gameManager.writeFile("/file", data);

      expect(writeFile).toHaveBeenCalledWith("/file", data);
    },
  );

  it("wraps the class only once", () => {
    installGameManager();
    writeArrayBuffersAsBytes();
    const patched = window.EJS_GameManager?.prototype.writeFile;
    writeArrayBuffersAsBytes();

    expect(window.EJS_GameManager?.prototype.writeFile).toBe(patched);
  });

  it("does nothing without the 4.2.3 global", () => {
    expect(() => writeArrayBuffersAsBytes()).not.toThrow();
  });
});

describe("installNetplayHostAudioTap", () => {
  class FakeAudioNode {
    targets: unknown[] = [];
    gain = { value: 1 };
    stream = { id: "capture" };
    context: FakeAudioContext;
    constructor(context: FakeAudioContext) {
      this.context = context;
    }
    connect(target: unknown) {
      this.targets.push(target);
      return target;
    }
  }
  class FakeAudioContext {
    destination = new FakeAudioNode(this);
    createGain() {
      return new FakeAudioNode(this);
    }
    createMediaStreamDestination() {
      return new FakeAudioNode(this);
    }
  }

  const nativeConnect = FakeAudioNode.prototype.connect;
  const fallbackStream = { id: "fallback" } as unknown as MediaStream;
  function createNetplay() {
    return {
      _captureHostAudio: vi.fn((): MediaStream | null => fallbackStream),
      _hostAudioDest: null as MediaStreamAudioDestinationNode | null,
      _audioBoostFactor: 1.5,
    };
  }

  beforeEach(() => {
    vi.stubGlobal("AudioNode", FakeAudioNode);
  });

  afterEach(() => {
    FakeAudioNode.prototype.connect = nativeConnect;
  });

  it("streams what the core plays to the destination", () => {
    const patch = installNetplayHostAudioTap();
    const context = new FakeAudioContext();
    const source = new FakeAudioNode(context);
    source.connect(context.destination);
    const netplay = createNetplay();
    patch(netplay);

    const stream = netplay._captureHostAudio();

    const output = netplay._hostAudioDest as unknown as FakeAudioNode;
    expect(stream).toBe(output.stream);
    const [played, boost] = source.targets as FakeAudioNode[];
    expect(played).toBe(context.destination);
    expect(boost?.targets).toEqual([output]);
    expect(boost?.gain.value).toBe(1.5);
  });

  it("leaves other connections alone", () => {
    installNetplayHostAudioTap();
    const context = new FakeAudioContext();
    const source = new FakeAudioNode(context);
    const gain = context.createGain();

    source.connect(gain);

    expect(source.targets).toEqual([gain]);
  });

  it("falls back to EmulatorJS capture before anything plays", () => {
    const patch = installNetplayHostAudioTap();
    const netplay = createNetplay();
    patch(netplay);

    expect(netplay._captureHostAudio()).toBe(fallbackStream);
  });

  it("tees each connection once when installed twice", () => {
    installNetplayHostAudioTap();
    installNetplayHostAudioTap();
    const context = new FakeAudioContext();
    const source = new FakeAudioNode(context);

    source.connect(context.destination);

    expect(source.targets).toHaveLength(2);
  });
});

describe("installEJSDefaultOptionsTrap", () => {
  beforeEach(() => {
    localStorage.clear();
    installEJSDefaultOptionsTrap();
  });

  afterEach(() => {
    delete (window as { EJS_emulator?: unknown }).EJS_emulator;
    delete window.EJS_GameManager;
    localStorage.clear();
  });

  it("writes 4.2.3 file data as bytes once the instance is assigned", () => {
    window.EJS_GameManager = class {
      writeFile() {}
    };
    window.EJS_emulator = makeEmulator({});

    expect(window.EJS_GameManager.prototype.__rommBytesPatched).toBe(true);
  });

  it("patches the instance when window.EJS_emulator is assigned", () => {
    const emulator = makeEmulator({});
    window.EJS_emulator = emulator;
    expect(window.EJS_emulator.__rommSettingsPatched).toBe(true);
  });

  it("falls back to defaults for keys missing from saved settings", () => {
    // Once any setting is saved, upstream preGetSetting returns undefined
    // for every key the user never touched (issue #3908).
    saveSettings({ shader: "crt-easymode.glslp" });
    const emulator = makeEmulator({ vsync: "disabled" });
    window.EJS_emulator = emulator;

    expect(emulator.preGetSetting("shader")).toBe("crt-easymode.glslp");
    expect(emulator.preGetSetting("vsync")).toBe("disabled");
    expect(emulator.preGetSetting("unknown")).toBe(null);
  });

  it("includes default core options on a fresh launch", () => {
    // Upstream getCoreSettings returns "" when localStorage has no saved
    // entry, dropping config.yaml core options entirely (issue #3946).
    const emulator = makeEmulator({
      "mupen64plus-FXAA": "1",
      "mupen64plus-OverscanTop": "11",
    });
    window.EJS_emulator = emulator;

    const output = emulator.getCoreSettings();
    expect(output).toContain("mupen64plus-FXAA = 1");
    expect(output).toContain("mupen64plus-OverscanTop = 11");
  });

  it("lets saved settings override default core options", () => {
    saveSettings({ "mupen64plus-FXAA": "0", shader: "crt-easymode.glslp" });
    const emulator = makeEmulator({
      "mupen64plus-FXAA": "1",
      "mupen64plus-OverscanTop": "11",
    });
    window.EJS_emulator = emulator;

    const output = emulator.getCoreSettings();
    expect(output).toContain("mupen64plus-FXAA = 0");
    expect(output).toContain("mupen64plus-OverscanTop = 11");
    expect(output).toContain('shader = "crt-easymode.glslp"');
  });

  it("recomputes constructor-captured values from defaults", () => {
    saveSettings({ shader: "crt-easymode.glslp" });
    const emulator = makeEmulator({
      rewindEnabled: "enabled",
      webgl2Enabled: "enabled",
    });
    window.EJS_emulator = emulator;

    expect(emulator.rewindEnabled).toBe(true);
    expect(emulator.webgl2Enabled).toBe(true);
  });

  it("does not re-patch an already patched instance", () => {
    const emulator = makeEmulator({});
    window.EJS_emulator = emulator;
    const patched = emulator.preGetSetting;
    window.EJS_emulator = emulator;
    expect(emulator.preGetSetting).toBe(patched);
  });

  it("assigns pads the gamepad handler saw before its listener to players", () => {
    const emulator = makeEmulator({});
    emulator.gamepadSelection = ["", "", "", ""];
    type Listener = (arg: { gamepadIndex: number }) => void;
    const listeners: Record<string, Listener> = {};
    emulator.gamepad = {
      gamepads: [{ index: 0, id: "pad" }, null, { index: 2, id: "pad" }],
      on(name: string, cb: Listener) {
        listeners[name] = cb;
      },
      dispatchEvent(name: string, arg: { gamepadIndex: number }) {
        listeners[name]?.(arg);
      },
    };
    // Mirrors EmulatorJS 4.2.3's listener: fill the first free player slot.
    const onConnected: Listener = ({ gamepadIndex }) => {
      const pad = emulator.gamepad.gamepads[gamepadIndex];
      const slot = emulator.gamepadSelection.indexOf("");
      if (slot !== -1)
        emulator.gamepadSelection[slot] = `${pad.id}_${pad.index}`;
    };
    emulator.gamepad.on("connected", onConnected);
    window.EJS_emulator = emulator;
    window.EJS_emulator = emulator;

    expect(emulator.gamepadSelection).toEqual(["pad_0", "pad_2", "", ""]);
  });

  it("keeps booting when a replayed connected handler throws", () => {
    const emulator = makeEmulator({});
    emulator.gamepad = {
      gamepads: [{ index: 1, id: "pad" }],
      dispatchEvent() {
        throw new TypeError("no such gamepad");
      },
    };
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});

    expect(() => {
      window.EJS_emulator = emulator;
    }).not.toThrow();
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });

  describe("with a pad at a sparse browser gamepad index", () => {
    type PadEvent = { gamepadIndex: number; type?: string; label?: string };
    type Listener = (event: PadEvent) => void;

    // Mirrors the EmulatorJS 4.2.3 GamepadHandler and the listeners
    // bindListeners registers on it, including their compact-list lookup.
    function makeGamepadEmulator() {
      const emulator = makeEmulator({});
      const pressed: string[] = [];
      emulator.gamepadSelection = ["", "", "", ""];
      emulator.gamepad = {
        gamepads: [{ index: 1, id: "pad" }],
        listeners: {} as Record<string, Listener>,
        on(name: string, cb: Listener) {
          this.listeners[name] = cb;
        },
        dispatchEvent(name: string, arg: PadEvent) {
          arg.type = name;
          this.listeners[name]?.(arg);
        },
      };
      const selectionFor = (gamepadIndex: number) => {
        const pad = emulator.gamepad.gamepads[gamepadIndex];
        return `${pad.id}_${pad.index}`;
      };
      emulator.gamepad.on("connected", ({ gamepadIndex }: PadEvent) => {
        const slot = emulator.gamepadSelection.indexOf("");
        if (slot !== -1)
          emulator.gamepadSelection[slot] = selectionFor(gamepadIndex);
      });
      emulator.gamepad.on("buttondown", ({ gamepadIndex, label }: PadEvent) => {
        const player = emulator.gamepadSelection.indexOf(
          selectionFor(gamepadIndex),
        );
        if (player !== -1) pressed.push(`${player}:${label}`);
      });
      return { emulator, pressed };
    }

    it("assigns the pad to a player and routes its buttons", () => {
      const { emulator, pressed } = makeGamepadEmulator();
      window.EJS_emulator = emulator;

      expect(emulator.gamepadSelection).toEqual(["pad_1", "", "", ""]);
      emulator.gamepad.dispatchEvent("buttondown", {
        gamepadIndex: 1,
        label: "BUTTON_1",
      });
      expect(pressed).toEqual(["0:BUTTON_1"]);
    });

    it("leaves builds that already look pads up by browser index alone", () => {
      const { emulator } = makeGamepadEmulator();
      emulator.getGamepadSelectionValue = () => null;
      const listener = emulator.gamepad.listeners.buttondown;
      window.EJS_emulator = emulator;

      expect(emulator.gamepad.listeners.buttondown).toBe(listener);
    });
  });

  describe("with a button mapped to an axis direction", () => {
    type AxisEvent = {
      gamepadIndex: number;
      axis: string;
      value: number;
      oldValue?: number;
    };

    // Mirrors the 4.2.3 gamepadEvent branch for a button mapped to an axis.
    function makeAxisEmulator(mapping: string) {
      const emulator = makeEmulator({});
      const inputs: number[] = [];
      emulator.gamepad = {
        gamepads: [{ index: 0, id: "pad" }],
        listeners: {} as Record<string, (event: AxisEvent) => void>,
      };
      emulator.gamepad.listeners.axischanged = (event: AxisEvent) => {
        const value = Math.abs(event.value) > 0.5 ? Math.sign(event.value) : 0;
        if (value === 0 || mapping === `${event.axis}:${value}`)
          inputs.push(value === 0 ? 0 : 1);
      };
      const move = (value: number, extra: Partial<AxisEvent> = {}) =>
        emulator.gamepad.listeners.axischanged({
          gamepadIndex: 0,
          axis: "EXTRA_STICK_4",
          value,
          ...extra,
        });
      return { emulator, inputs, move };
    }

    it("releases a trigger that rests at the opposite extreme", () => {
      const { emulator, inputs, move } = makeAxisEmulator("EXTRA_STICK_4:1");
      window.EJS_emulator = emulator;

      move(1);
      move(-1);
      expect(inputs).toEqual([1, 0]);
    });

    it("leaves builds that send oldValue to release on their own", () => {
      const { emulator, inputs, move } = makeAxisEmulator("EXTRA_STICK_4:1");
      window.EJS_emulator = emulator;

      move(1, { oldValue: -1 });
      move(-1, { oldValue: 1 });
      expect(inputs).toEqual([1]);
    });
  });

  it("hands an FBNeo BIOS archive to the core whole on the 4.2.3 build", () => {
    const emulator = makeEmulator({});
    Object.assign(emulator.config, {
      system: "fbneo",
      biosUrl: "/api/firmware/1/content/neogeo.zip",
    });
    // Mirrors EmulatorJS 4.2.3's generic core lookup.
    emulator.getCores = () => ({ arcade: ["fbneo"], mame: ["mame2003"] });
    emulator.getCore = function (generic?: boolean) {
      const cores = this.getCores();
      if (!generic) return this.config.system;
      return (
        Object.keys(cores).find((k) => cores[k].includes(this.config.system)) ??
        this.config.system
      );
    };
    emulator.downloadGameFile = () => {};
    window.EJS_emulator = emulator;

    expect(emulator.config.biosUrl).toBe("");
    expect(emulator.config.externalFiles).toEqual({
      "/neogeo.zip": "/api/firmware/1/content/neogeo.zip",
    });
  });

  describe("cheats", () => {
    function makeCheatEmulator(
      cheats: { desc: string; code: string; checked: boolean }[],
    ) {
      const emulator = makeEmulator({});
      emulator.cheats = cheats;
      emulator.gameManager = { setCheat: vi.fn(), resetCheat: vi.fn() };
      window.EJS_emulator = emulator;
      return emulator;
    }

    it("never hands a disabled cheat to the core", () => {
      // fceumm applies every code it receives, whatever the flag (#4208).
      const emulator = makeCheatEmulator([
        { desc: "lives", code: "SLUSZTVS", checked: false },
      ]);

      emulator.cheatChanged(false, "SLUSZTVS", 0);

      expect(emulator.gameManager.resetCheat).toHaveBeenCalled();
      expect(emulator.gameManager.setCheat).not.toHaveBeenCalled();
    });

    it("reapplies the other enabled cheats when one is turned off", () => {
      const emulator = makeCheatEmulator([
        { desc: "lives", code: "SLUSZTVS", checked: false },
        { desc: "time", code: "AAAAAAAA", checked: true },
      ]);

      emulator.cheatChanged(false, "SLUSZTVS", 0);

      expect(emulator.gameManager.setCheat).toHaveBeenCalledExactlyOnceWith(
        1,
        true,
        "AAAAAAAA",
      );
    });

    it("drops a checked cheat that is being removed", () => {
      const emulator = makeCheatEmulator([
        { desc: "lives", code: "SLUSZTVS", checked: true },
      ]);

      emulator.cheatChanged(false, "SLUSZTVS", 0);

      expect(emulator.gameManager.setCheat).not.toHaveBeenCalled();
    });

    it("enables a cheat without resetting the others", () => {
      const emulator = makeCheatEmulator([
        { desc: "lives", code: "SLUSZTVS", checked: true },
      ]);

      emulator.cheatChanged(true, "SLUSZTVS", 0);

      expect(emulator.gameManager.resetCheat).not.toHaveBeenCalled();
      expect(emulator.gameManager.setCheat).toHaveBeenCalledWith(
        0,
        true,
        "SLUSZTVS",
      );
    });
  });

  describe("disk selection", () => {
    it("skips the disk the menu selects while the game boots", () => {
      // 4.2.3 crashes on it with a multi-disk game (EmulatorJS#1260).
      const emulator = makeEmulator({});
      const original = emulator.menuOptionChanged;
      window.EJS_emulator = emulator;

      emulator.menuOptionChanged("disk", "0");

      expect(original).not.toHaveBeenCalled();
    });

    it("forwards a disk swap once the game runs", () => {
      const emulator = makeEmulator({});
      const original = emulator.menuOptionChanged;
      window.EJS_emulator = emulator;
      emulator.started = true;

      emulator.menuOptionChanged("disk", "1");

      expect(original).toHaveBeenCalledExactlyOnceWith("disk", "1");
    });

    it("forwards other options before the game runs", () => {
      const emulator = makeEmulator({});
      const original = emulator.menuOptionChanged;
      window.EJS_emulator = emulator;

      emulator.menuOptionChanged("shader", "crt-easymode.glslp");

      expect(original).toHaveBeenCalledExactlyOnceWith(
        "shader",
        "crt-easymode.glslp",
      );
    });
  });
});

describe("createSaveSyncTracker", () => {
  const bytes = (...values: number[]) => new Uint8Array(values);
  const server = bytes(9, 9);
  const a = bytes(1, 2, 3);
  const b = bytes(4, 5, 6);

  it("holds new bytes once they have been stable for two ticks", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    // The first tick with new bytes may be a save the core is mid-write on.
    expect(tracker.offer(a, 0)).toBe("idle");
    // The second identical tick proves it settled.
    expect(tracker.offer(bytes(1, 2, 3), 1000)).toBe("hold");
  });

  it("holds each settled save once", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    tracker.offer(a, 0);
    expect(tracker.offer(a, 1000)).toBe("hold");
    expect(tracker.offer(a, 2000)).toBe("idle");
    expect(tracker.offer(b, 3000)).toBe("idle");
    expect(tracker.offer(b, 4000)).toBe("hold");
  });

  it("holds a save again once a restore started the SRAM over", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    tracker.offer(a, 0);
    expect(tracker.offer(a, 1000)).toBe("hold");
    tracker.baseline(b);
    tracker.offer(a, 2000);
    expect(tracker.offer(a, 3000)).toBe("hold");
  });

  it("uploads once the SRAM has been quiet long enough", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    tracker.offer(a, 0);
    tracker.offer(a, 1000);
    expect(tracker.offer(a, SAVE_SYNC_QUIET_MS - 1)).toBe("idle");
    expect(tracker.offer(a, SAVE_SYNC_QUIET_MS)).toBe("upload");
  });

  it("uploads a burst of writes after the longest wait, never sooner", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    for (let now = 0; now <= SAVE_SYNC_MAX_WAIT_MS; now += 2000) {
      const save = now % 4000 === 0 ? a : b;
      expect(tracker.offer(save, now)).toBe("idle");
      expect(tracker.offer(save, now + 1000)).toBe(
        now >= SAVE_SYNC_MAX_WAIT_MS ? "upload" : "hold",
      );
    }
  });

  it("starts the wait over once a capped upload goes through", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    tracker.offer(a, 0);
    tracker.offer(a, 1000);
    expect(tracker.offer(a, SAVE_SYNC_MAX_WAIT_MS + 1000)).toBe("upload");
    tracker.markUploaded(a);
    const next = SAVE_SYNC_MAX_WAIT_MS + 1500;
    expect(tracker.offer(b, next)).toBe("idle");
    expect(tracker.offer(b, next + 1000)).toBe("hold");
  });

  it("starts the wait over once the SRAM is back to what the server holds", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    tracker.offer(a, 0);
    tracker.offer(a, 1000);
    tracker.offer(server, 2000);
    tracker.offer(server, 3000);
    const later = SAVE_SYNC_MAX_WAIT_MS * 2;
    expect(tracker.offer(a, later)).toBe("idle");
    expect(tracker.offer(a, later + 1000)).toBe("idle");
    expect(tracker.offer(a, later + SAVE_SYNC_QUIET_MS)).toBe("upload");
  });

  it("uploads nothing while the save is unchanged from the last upload", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    expect(tracker.offer(bytes(9, 9), 0)).toBe("idle");
    expect(tracker.offer(bytes(9, 9), 1000)).toBe("idle");
    tracker.offer(a, 2000);
    expect(tracker.offer(bytes(1, 2, 3), 3000)).toBe("hold");
    tracker.markUploaded(a);
    expect(tracker.offer(bytes(1, 2, 3), SAVE_SYNC_MAX_WAIT_MS * 2)).toBe(
      "idle",
    );
  });

  it("reports pending changes without waiting for a second tick", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    expect(tracker.hasChanges(bytes(9, 9))).toBe(false);
    expect(tracker.hasChanges(a)).toBe(true);
    tracker.markUploaded(a);
    expect(tracker.hasChanges(bytes(1, 2, 3))).toBe(false);
    tracker.baseline(b);
    expect(tracker.hasChanges(bytes(4, 5, 6))).toBe(false);
    expect(tracker.hasChanges(a)).toBe(true);
  });

  it("never settles a value that keeps changing between ticks", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(null);
    expect(tracker.offer(a, 0)).toBe("idle");
    expect(tracker.offer(b, SAVE_SYNC_MAX_WAIT_MS)).toBe("idle");
    expect(tracker.offer(bytes(7), SAVE_SYNC_MAX_WAIT_MS * 2)).toBe("idle");
    expect(tracker.offer(bytes(7), SAVE_SYNC_MAX_WAIT_MS * 2 + 1000)).toBe(
      "hold",
    );
  });

  it("re-offers a save whose upload failed", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(server);
    tracker.offer(a, 0);
    tracker.offer(a, 1000);
    expect(tracker.offer(a, SAVE_SYNC_QUIET_MS)).toBe("upload");
    // No markUploaded: the upload failed. The next stable tick tries again.
    expect(tracker.offer(a, SAVE_SYNC_QUIET_MS + 1000)).toBe("upload");
  });

  it("knows which bytes the server already holds", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(bytes(1, 2, 3));

    expect(tracker.isUploaded(bytes(1, 2, 3))).toBe(true);
    expect(tracker.isUploaded(bytes(1, 2, 4))).toBe(false);

    tracker.markUploaded(bytes(1, 2, 4));

    expect(tracker.isUploaded(bytes(1, 2, 4))).toBe(true);
    expect(tracker.isUploaded(bytes(1, 2, 3))).toBe(false);
  });

  it("holds a baseline the tick ignores but a forced write still persists", () => {
    const tracker = createSaveSyncTracker();
    tracker.baseline(bytes(1, 2, 3));

    expect(tracker.offer(bytes(1, 2, 3), 0)).toBe("idle");
    expect(tracker.offer(bytes(1, 2, 3), 1000)).toBe("idle");
    expect(tracker.isUploaded(bytes(1, 2, 3))).toBe(false);

    expect(tracker.offer(bytes(9), 2000)).toBe("idle");
    expect(tracker.offer(bytes(9), 3000)).toBe("hold");

    // Once something was uploaded, returning to the baseline bytes is a change.
    tracker.markUploaded(bytes(9));
    expect(tracker.offer(bytes(1, 2, 3), 4000)).toBe("idle");
    expect(tracker.offer(bytes(1, 2, 3), 5000)).toBe("hold");
  });

  it("compares content, not identity, and treats a resize as a change", () => {
    const tracker = createSaveSyncTracker();
    tracker.seed(null);
    expect(tracker.offer(bytes(1, 2, 3), 0)).toBe("idle");
    expect(tracker.offer(bytes(1, 2, 3), 1000)).toBe("hold");
    expect(tracker.offer(bytes(1, 2, 3, 0), 2000)).toBe("idle");
  });
});

describe("pollSaveFiles", () => {
  const emulatorWith = (sramBytes: number) => ({
    started: true,
    gameManager: {
      saveSaveFiles: vi.fn(),
      getSaveFile: () => new Uint8Array(sramBytes),
    },
  });

  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("flushes every second while the game runs and stops on demand", () => {
    const emulator = emulatorWith(128 * 1024);
    const stop = pollSaveFiles(emulator);

    vi.advanceTimersByTime(2000);
    expect(emulator.gameManager.saveSaveFiles).toHaveBeenCalledTimes(2);

    emulator.started = false;
    vi.advanceTimersByTime(1000);
    expect(emulator.gameManager.saveSaveFiles).toHaveBeenCalledTimes(2);

    emulator.started = true;
    stop();
    vi.advanceTimersByTime(5000);
    expect(emulator.gameManager.saveSaveFiles).toHaveBeenCalledTimes(2);
  });

  it("slows down for a save too big to copy every second", () => {
    const emulator = emulatorWith(4 * 1024 * 1024);
    const stop = pollSaveFiles(emulator);

    vi.advanceTimersByTime(4095);
    expect(emulator.gameManager.saveSaveFiles).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(emulator.gameManager.saveSaveFiles).toHaveBeenCalledOnce();
    stop();
  });
});

describe("captureScreenshot", () => {
  /* eslint-disable @typescript-eslint/no-explicit-any */
  afterEach(() => {
    delete (window as any).EJS_emulator;
  });

  it("reads the live canvas through the game manager", async () => {
    const shot = new ArrayBuffer(8);
    (window as any).EJS_emulator = {
      gameManager: { screenshot: () => Promise.resolve(shot) },
    };

    await expect(captureScreenshot()).resolves.toBe(shot);
  });

  // A save or state still has to reach the server without its picture.
  it("returns nothing when the emulator has no game manager yet", async () => {
    (window as any).EJS_emulator = {};

    await expect(captureScreenshot()).resolves.toBeUndefined();
  });

  it("swallows a capture that throws", async () => {
    (window as any).EJS_emulator = {
      gameManager: {
        screenshot: () => Promise.reject(new Error("canvas is gone")),
      },
    };

    await expect(captureScreenshot()).resolves.toBeUndefined();
  });

  it("treats an empty readback as no picture", async () => {
    (window as any).EJS_emulator = {
      gameManager: { screenshot: () => Promise.resolve(new ArrayBuffer(0)) },
    };

    await expect(captureScreenshot()).resolves.toBeUndefined();
  });

  // EmulatorJS waits for its screenshot by polling the filesystem forever, and
  // a capture deletes the file the one before it is still waiting on.
  it("takes one capture at a time", async () => {
    const order: string[] = [];
    let release: (() => void) | undefined;
    const first = new Promise<ArrayBuffer>((resolve) => {
      release = () => resolve(new ArrayBuffer(8));
    });
    const screenshot = vi
      .fn()
      .mockImplementationOnce(() => {
        order.push("first");
        return first;
      })
      .mockImplementationOnce(() => {
        order.push("second");
        return Promise.resolve(new ArrayBuffer(4));
      });
    (window as any).EJS_emulator = { gameManager: { screenshot } };

    const pending = [captureScreenshot(), captureScreenshot()];
    await vi.waitFor(() => expect(order).toEqual(["first"]));

    release?.();
    await Promise.all(pending);

    expect(order).toEqual(["first", "second"]);
  });

  // That poll runs for the rest of the session unless the file turns up.
  it("releases a capture that never arrived", async () => {
    vi.useFakeTimers();
    const writeFile = vi.fn();
    (window as any).EJS_emulator = {
      gameManager: {
        FS: { writeFile },
        screenshot: () => new Promise(() => {}),
      },
    };

    const capture = captureScreenshot();
    await vi.advanceTimersByTimeAsync(3000);

    await expect(capture).resolves.toBeUndefined();
    expect(writeFile).toHaveBeenCalledWith(
      "/screenshot.png",
      new Uint8Array(0),
    );
    vi.useRealTimers();
  });
});

describe("dumpSaveFile", () => {
  /* eslint-disable @typescript-eslint/no-explicit-any */
  afterEach(() => {
    (window as any).EJS_emulator = undefined;
  });

  // A state restores the SRAM into the core's memory, not into the file, so a
  // read that skips the dump hands back bytes from before the restore.
  it("has the core write its SRAM out before reading it", () => {
    const getSaveFile = vi.fn(() => new Uint8Array([1, 2, 3]));
    (window as any).EJS_emulator = { gameManager: { getSaveFile } };

    expect(dumpSaveFile()).toEqual(new Uint8Array([1, 2, 3]));
    expect(getSaveFile).toHaveBeenCalledWith(true);
  });

  it("has nothing to offer before the emulator is up", () => {
    expect(dumpSaveFile()).toBeNull();
  });
  /* eslint-enable @typescript-eslint/no-explicit-any */
});

describe("loadEmulatorJSSave", () => {
  /* eslint-disable @typescript-eslint/no-explicit-any */
  const path = "/data/saves/nds/game.sav";
  function mountEmulator(existing: Uint8Array | null) {
    const files = new Map<string, Uint8Array>();
    if (existing) files.set(path, existing);
    const FS = {
      analyzePath: (p: string) => ({ exists: files.has(p) || p !== path }),
      mkdir: vi.fn(),
      readFile: (p: string) => files.get(p),
      unlink: (p: string) => files.delete(p),
      writeFile: (p: string, bytes: Uint8Array) => files.set(p, bytes),
    };
    const loadSaveFiles = vi.fn();
    const restart = vi.fn();
    (window as any).EJS_emulator = {
      gameManager: { FS, getSaveFilePath: () => path, loadSaveFiles, restart },
    };
    return { files, loadSaveFiles, restart };
  }

  afterEach(() => {
    (window as any).EJS_emulator = undefined;
  });

  it("reports a change when the browser had no save cached", () => {
    const { files, loadSaveFiles } = mountEmulator(null);

    expect(loadEmulatorJSSave(new Uint8Array([1, 2]))).toBe(true);
    expect(files.get(path)).toEqual(new Uint8Array([1, 2]));
    expect(loadSaveFiles).toHaveBeenCalledOnce();
  });

  it("reports a change when the cached save differs", () => {
    mountEmulator(new Uint8Array([9]));

    expect(loadEmulatorJSSave(new Uint8Array([1, 2]))).toBe(true);
  });

  it("reports no change when the core booted with the same save", () => {
    mountEmulator(new Uint8Array([1, 2]));

    expect(loadEmulatorJSSave(new Uint8Array([1, 2]))).toBe(false);
  });

  it("restarts a freshly booted core when the save changed", () => {
    const { files, restart } = mountEmulator(null);

    bootEmulatorJSSave(new Uint8Array([1, 2]));

    expect(files.get(path)).toEqual(new Uint8Array([1, 2]));
    expect(restart).toHaveBeenCalledOnce();
  });

  it("leaves a core that booted with the same save running", () => {
    const { restart } = mountEmulator(new Uint8Array([1, 2]));

    bootEmulatorJSSave(new Uint8Array([1, 2]));

    expect(restart).not.toHaveBeenCalled();
  });

  it("hands a PPSSPP save to its save folders, not the save file", () => {
    const { files, loadSaveFiles } = mountEmulator(null);
    const emulator = (window as any).EJS_emulator;
    emulator.getCore = () => "ppsspp";
    emulator.gameManager.FS.readdir = () => [];
    adaptPpssppSaves(emulator, { save_target: null, save_target_layout: null });

    expect(() => loadEmulatorJSSave(new Uint8Array([1, 2]))).toThrow();
    expect(files.has(path)).toBe(false);
    expect(loadSaveFiles).not.toHaveBeenCalled();
  });

  it("leaves a PPSSPP core running after restoring its boot save", () => {
    const { files, restart } = mountEmulator(null);
    const emulator = (window as any).EJS_emulator;
    emulator.getCore = () => "ppsspp";
    Object.assign(emulator.gameManager.FS, {
      readdir: () => [],
      rmdir: vi.fn(),
    });
    adaptPpssppSaves(emulator, { save_target: null, save_target_layout: null });

    bootEmulatorJSSave(
      zipSync({ "ULUS10041DATA00/DATA.BIN": new Uint8Array([1]) }),
    );

    expect(
      files.get("/data/saves/nds/PSP/SAVEDATA/ULUS10041DATA00/DATA.BIN"),
    ).toEqual(new Uint8Array([1]));
    expect(restart).not.toHaveBeenCalled();
  });
  /* eslint-enable @typescript-eslint/no-explicit-any */
});

describe("resolveScreenshot", () => {
  /* eslint-disable @typescript-eslint/no-explicit-any */
  afterEach(() => {
    delete (window as any).EJS_emulator;
  });

  it("prefers the live canvas over what EmulatorJS passed", async () => {
    const live = new ArrayBuffer(8);
    (window as any).EJS_emulator = {
      gameManager: { screenshot: () => Promise.resolve(live) },
    };

    await expect(resolveScreenshot(new ArrayBuffer(4))).resolves.toBe(live);
  });

  it("falls back to EmulatorJS's picture when the canvas gives none", async () => {
    const fallback = new ArrayBuffer(4);
    (window as any).EJS_emulator = {};

    await expect(resolveScreenshot(fallback)).resolves.toBe(fallback);
    await expect(resolveScreenshot()).resolves.toBeUndefined();
  });
  /* eslint-enable @typescript-eslint/no-explicit-any */
});

describe("heldFor", () => {
  const held = (bytes: ArrayBuffer) => ({
    bytes,
    fileName: "game.srm",
    screenshot: new Uint8Array([9, 9]).buffer,
  });

  it("hands back the row holding these exact bytes", () => {
    const row = held(new Uint8Array([1, 2, 3]).buffer);

    expect(heldFor(row, new Uint8Array([1, 2, 3]))).toBe(row);
  });

  // The game wrote again, so the row pictures a moment that has passed.
  it("lets go once the save has moved on", () => {
    const row = held(new Uint8Array([1, 2, 3]).buffer);

    expect(heldFor(row, new Uint8Array([1, 2, 4]))).toBeNull();
  });

  it("has nothing to offer when nothing is held", () => {
    expect(heldFor(null, new Uint8Array([1]))).toBeNull();
  });
});

describe("buildStateFormData", () => {
  const bytes = new Uint8Array([1, 2, 3]).buffer;

  it("adds the screenshot part only when there is a picture", () => {
    expect(
      buildStateFormData(bytes, bytes).get("screenshotFile"),
    ).toBeInstanceOf(Blob);
    expect(buildStateFormData(bytes).get("screenshotFile")).toBeNull();
    expect(buildStateFormData(bytes).get("stateFile")).toBeInstanceOf(Blob);
  });
});

describe("axisSkippedZero", () => {
  it("detects a jump between opposite directions", () => {
    expect(axisSkippedZero(-1, 1)).toBe(true);
    expect(axisSkippedZero(0.9, -0.8)).toBe(true);
  });

  it("ignores moves through or into the dead zone", () => {
    expect(axisSkippedZero(-1, 0)).toBe(false);
    expect(axisSkippedZero(0, 1)).toBe(false);
    expect(axisSkippedZero(-0.4, 1)).toBe(false);
    expect(axisSkippedZero(1, 0.7)).toBe(false);
  });
});
