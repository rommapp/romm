// useOnlinePlay: one player's way through online play, from the list of rooms
// to the running game. It joins the room on the server, the lines to the other
// players, the match they run in step, and this player's saves.
import { useEventListener, useIntervalFn } from "@vueuse/core";
import {
  computed,
  onScopeDispose,
  reactive,
  ref,
  shallowRef,
  type Ref,
} from "vue";
import { useI18n } from "vue-i18n";
import type { RoomsResponse } from "@/__generated__";
import { useIsAlive } from "@/composables/useIsAlive";
import { useSnackbar } from "@/composables/useSnackbar";
import { fetchRooms } from "@/islands/netplay/api";
import { RoomRefused, type Refusal } from "@/islands/netplay/contract";
import {
  ControlReader,
  controlsFor,
  type TouchState,
} from "@/islands/netplay/controls";
import {
  EXPERIMENTAL_CORES,
  maxPlayersFor,
  loadCore,
  type LoadedCore,
} from "@/islands/netplay/cores";
import {
  downloadGame,
  UnreadableGame,
  type Cartridge,
} from "@/islands/netplay/game";
import {
  Match,
  type EndReason,
  type Mismatch,
  type Phase,
} from "@/islands/netplay/match";
import type { GameTag } from "@/islands/netplay/messages";
import { padLayout, type PadLayout } from "@/islands/netplay/pads";
import { FrameAudio } from "@/islands/netplay/rollback/audio";
import { Netcore, type Machine } from "@/islands/netplay/rollback/core";
import { LinkNetcore } from "@/islands/netplay/rollback/link";
import { NEUTRAL } from "@/islands/netplay/rollback/protocol";
import type { SessionStats } from "@/islands/netplay/rollback/session";
import { RoomClient, type OpenOptions } from "@/islands/netplay/room";
import { BatterySave, type SaveChoice } from "@/islands/netplay/saves";
import { createNetplaySocket } from "@/islands/netplay/socket";
import { startTicker } from "@/islands/netplay/ticker";
import { Mesh, type Path } from "@/islands/netplay/transport";
import romApi from "@/services/api/rom";
import storeAuth from "@/stores/auth";
import storeConfig from "@/stores/config";
import storeHeartbeat from "@/stores/heartbeat";
import type { DetailedRom } from "@/stores/roms";
import { browserDeviceId } from "@/utils/saveSync/browserDevice";
import { createRetryBackoff } from "@/utils/saveSync/retryBackoff";
import { uuidv7 } from "@/utils/uuid";
import { createSaveSyncTracker } from "@/views/Player/emulatorJSRuntime";

/** What names a core that runs two linked machines, after the single one's name. */
const LINK_SUFFIX = /_link$/;
const SAVE_POLL_MS = 1000;
const STATS_MS = 500;
/** How long leaving a link room waits for the other side's word on a save. */
const PACT_WAIT_MS = 6000;
/** Lets the goodbye out before its line closes. */
const GOODBYE_MS = 300;

export type EntryError =
  | Refusal
  | "unknown"
  /** The same user came in from another tab. */
  | "elsewhere"
  /** This server has no build of the core. */
  | "core"
  /** The game could not be downloaded. */
  | "download"
  /** The game sits in an archive the browser cannot open. */
  | "archive"
  /** The other player's game is hidden or gone for this player. */
  | "theirGame";

export interface LobbySeat {
  id: string;
  name: string;
  isSelf: boolean;
  isHost: boolean;
  mismatch: Mismatch | null;
  path: Path;
  /** Round trip in milliseconds. */
  ping: number | null;
}

export interface CreateRoom {
  name: string;
  password: string;
  maxPlayers: number;
  link: boolean;
}

interface OnlinePlayInput {
  rom: Ref<DetailedRom | null>;
  /** The core picked for playing alone, kept when online play has it too. */
  core: Ref<string | null>;
  /** The files to boot, or none for the whole ROM. */
  files: () => number[];
  save: () => SaveChoice;
}

/** What entering a room sets up, and leaving it tears down. */
interface Seat {
  room: RoomClient;
  mesh: Mesh;
  match: Match;
  core: LoadedCore;
  battery: BatterySave;
  link: boolean;
  cartridges: Map<string, Cartridge>;
}

const cartridgeKey = (tag: GameTag) => `${tag.romId}:${tag.hash}`;

export function useOnlinePlay(input: OnlinePlayInput) {
  const { t } = useI18n();
  const snackbar = useSnackbar();
  const auth = storeAuth();
  const configStore = storeConfig();
  const heartbeat = storeHeartbeat();
  const alive = useIsAlive();

  const coresIn = (maps: Record<string, string[]>) =>
    maps[input.rom.value?.platform_slug.toLowerCase() ?? ""] ?? [];
  const core = computed(() => {
    const cores = coresIn(heartbeat.value.EMULATION.ROLLBACK_CORES);
    return cores.find((name) => name === input.core.value) ?? cores[0] ?? null;
  });
  const linkCore = computed(
    () => coresIn(heartbeat.value.EMULATION.LINK_CORES)[0] ?? null,
  );
  /** The core that plays the same games alone, whose settings and saves apply. */
  const soloCore = computed(
    () => core.value ?? linkCore.value?.replace(LINK_SUFFIX, "") ?? null,
  );

  const rooms = ref<Record<string, RoomsResponse>>({});
  const loadingRooms = ref(false);
  const step = ref<"browse" | "entering" | "lobby" | "game">("browse");
  const error = ref<EntryError | null>(null);
  const progress = ref<number | null>(null);
  const leaving = ref(false);
  const lobby = reactive({
    name: "",
    link: false,
    isHost: false,
    isReady: false,
    canReady: false,
    canStart: false,
    seats: [] as LobbySeat[],
  });
  const game = reactive({
    phase: "lobby" as Phase,
    ended: null as EndReason | null,
    seat: -1,
    missing: [] as { name: string; left: boolean }[],
    pausedBy: null as string | null,
    path: "silent" as Path,
    ping: null as number | null,
    aspect: 4 / 3,
    savePending: false,
  });
  /** The on-screen controls of the core in play. */
  const layout = shallowRef<PadLayout | null>(null);
  const stats = shallowRef<SessionStats | null>(null);

  let seat: Seat | null = null;
  /** Counts the rooms entered or given up, so a cancelled one goes no further. */
  let entry = 0;
  const names = new Map<string, string>();
  let context: AudioContext | null = null;
  let audio: FrameAudio | null = null;
  let volume = 1;
  let controls: ControlReader | null = null;
  let handsOff = false;
  let canvas: CanvasRenderingContext2D | null = null;
  let stopTicker: (() => void) | null = null;
  let tracker = createSaveSyncTracker();
  let baselined = false;
  const backoff = createRetryBackoff();

  // ── Rooms ────────────────────────────────────────────────
  async function refresh() {
    const { rom } = input;
    if (!rom.value) return;
    loadingRooms.value = true;
    rooms.value = await fetchRooms(rom.value.id);
    loadingRooms.value = false;
  }

  async function create(options: CreateRoom) {
    const open: OpenOptions = {
      roomName: options.name,
      maxPlayers: options.link ? 2 : options.maxPlayers,
      link: options.link,
      ...(options.password ? { password: options.password } : {}),
    };
    await enter(options.name, options.link, (room, ticket) =>
      room.open(uuidv7(), ticket, open),
    );
  }

  async function join(id: string, password?: string) {
    const found = rooms.value[id];
    if (!found) return;
    await enter(found.room_name, found.link, (room, ticket) =>
      room.join(id, ticket, password),
    );
  }

  async function enter(
    name: string,
    link: boolean,
    take: (
      room: RoomClient,
      ticket: Parameters<RoomClient["join"]>[1],
    ) => Promise<void>,
  ) {
    const rom = input.rom.value;
    const coreName = link ? linkCore.value : core.value;
    if (!rom || !coreName || step.value !== "browse") return;
    step.value = "entering";
    error.value = null;
    const current = ++entry;
    wakeAudio();
    let entering: Seat | null = null;
    try {
      const loaded = await loadCore(coreName).catch((cause: unknown) => {
        console.error("Loading the netplay core failed", cause);
        throw new EntryFailure("core");
      });
      const deviceId = await thisDevice();
      if (!alive.value || current !== entry) return;
      entering = sitDown(
        rom,
        loaded,
        link,
        soloCore.value ?? coreName,
        deviceId,
      );
      seat = entering;
      Object.assign(lobby, { name, link });
      await take(entering.room, {
        gameId: rom.id,
        core: coreName,
        build: loaded.build,
        playerName: auth.user?.username ?? "",
      });
      if (seat !== entering) return;
      step.value = "lobby";
      update();
      await loadOwnGame(entering, rom);
    } catch (cause) {
      if (current !== entry || (entering && seat !== entering)) return;
      error.value = reasonOf(cause);
      standUp();
      if (error.value !== "password") void refresh();
    }
  }

  function sitDown(
    rom: DetailedRom,
    loaded: LoadedCore,
    link: boolean,
    saveCore: string,
    deviceId: string | undefined,
  ): Seat {
    const self = uuidv7();
    const cartridges = new Map<string, Cartridge>();
    const room: RoomClient = new RoomClient(createNetplaySocket(), self, {
      onPlayers: (players) => {
        const ids = Object.keys(players).sort(
          (a, b) => players[a]!.slot - players[b]!.slot,
        );
        for (const id of ids) names.set(id, players[id]!.player_name);
        for (const id of ids) if (id !== self) mesh.add(id);
        for (const id of mesh.links.keys()) {
          // Without a goodbye they may only have lost the server, and come back
          // with this line's message count.
          if (!ids.includes(id) && match.saidGoodbye(id)) mesh.remove(id);
        }
        match.setPlayers(ids);
      },
      onSignal: (peer, signal) =>
        void mesh.links.get(peer)?.receiveSignal(signal),
      onDatagram: (peer, bytes) => mesh.links.get(peer)?.receiveDatagram(bytes),
      onStream: (peer, bytes) => mesh.links.get(peer)?.receiveStream(bytes),
      onReturn: () => mesh.refresh(),
      onReplaced: () => {
        error.value = "elsewhere";
        standUp();
      },
    });
    const mesh: Mesh = new Mesh({
      self,
      relay: room,
      createConnection: createPeerConnection,
      onInput: (peer, bytes) => match.receiveInput(peer, bytes),
      onMessage: (peer, bytes) => match.receiveMessage(peer, bytes),
      onPath: () => match.linesChanged(),
    });
    const battery = new BatterySave(rom, saveCore, input.save(), deviceId);
    const match: Match = new Match({
      self,
      link,
      core: loaded.core,
      build: loaded.build,
      lines: {
        post: (peer, message) => mesh.post(peer, message),
        sendInput: (bytes) => mesh.sendInput(bytes),
        path: (peer) => mesh.links.get(peer)?.path ?? "silent",
        rtt: (peer) => mesh.links.get(peer)?.rtt ?? null,
      },
      boot: async (games, at, { options, clock }) => {
        const images = games.map((tag) => cartridges.get(cartridgeKey(tag))!);
        const settings = {
          // Emscripten may detach what it is given, and a room can boot twice.
          wasmBinary: loaded.wasmBinary.slice(0),
          canvas: document.createElement("canvas"),
          options,
        };
        return link
          ? LinkNetcore.bootPair(loaded.factory, images, at, clock, settings)
          : Netcore.boot(loaded.factory, images[0]!, settings);
      },
      onChange: () => {
        if (seat?.match === match) update();
      },
      onFrame: (machine) => {
        takeBaseline(machine);
        audio?.push(machine.sound());
      },
      onLinkSave: (bytes) => void store(battery, bytes),
      onResync: () => snackbar.warning(t("netplay.drifted")),
    });
    return { room, mesh, match, core: loaded, battery, link, cartridges };
  }

  async function loadOwnGame(at: Seat, rom: DetailedRom) {
    const { match } = at;
    const save = await at.battery.read().catch((cause: unknown) => {
      console.error("Reading the save for netplay failed", cause);
      throw new EntryFailure("download");
    });
    // Guests load the very files the host picked, once the host says which.
    const files = at.link ? input.files() : await hostFiles(at);
    if (seat !== at) return;
    progress.value = 0;
    const cartridge = await download(rom, files);
    if (seat !== at) return;
    progress.value = null;
    at.cartridges.set(cartridgeKey(cartridge), cartridge);
    match.setGame(tagOf(cartridge), save);
    // A running room has a seat waiting, and nobody left to press Start.
    if (match.isRunning()) match.setReady(true);
    update();
  }

  function hostFiles(at: Seat): Promise<number[]> {
    const { match, room } = at;
    return new Promise((resolve) => {
      const look = () => {
        if (seat !== at) return;
        const { host } = match;
        if (host === room.self) resolve(input.files());
        else {
          const others = Object.keys(room.players).map((id) =>
            id === room.self ? null : match.gameOf(id),
          );
          const files = others.find((tag) => tag !== null)?.files;
          if (files) resolve(files);
          else setTimeout(look, 200);
        }
      };
      look();
    });
  }

  async function download(rom: DetailedRom, files: number[]) {
    try {
      return await downloadGame(rom, files, (done) => (progress.value = done));
    } catch (cause) {
      console.error("Downloading the game for netplay failed", cause);
      throw new EntryFailure(
        cause instanceof UnreadableGame ? "archive" : "download",
      );
    }
  }

  const fetchingTheirs = new Set<string>();
  const theirBackoff = createRetryBackoff();
  /** In a link room, reads the other player's game from RomM as well. */
  async function loadTheirGame(at: Seat) {
    const peer =
      at.match.host === at.room.self ? lobby.seats[1] : lobby.seats[0];
    const tag = peer && !peer.isSelf ? at.match.gameOf(peer.id) : null;
    // The server checked the game it lists, and a peer can claim any other.
    if (!tag || String(tag.romId) !== at.room.players[peer!.id]?.game_id) {
      return;
    }
    const key = cartridgeKey(tag);
    if (at.cartridges.has(key) || fetchingTheirs.has(key)) return;
    if (!theirBackoff.ready()) return;
    fetchingTheirs.add(key);
    try {
      const { data } = await romApi.getRom({ romId: tag.romId });
      const cartridge = await downloadGame(data, tag.files);
      if (cartridge.hash !== tag.hash) throw new Error("Another version");
      at.cartridges.set(key, cartridge);
      theirBackoff.reset();
      if (seat !== at) return;
      if (error.value === "theirGame") error.value = null;
      update();
    } catch (cause) {
      console.error("Reading the other player's game failed", cause);
      theirBackoff.failed();
      if (seat === at) error.value = "theirGame";
    } finally {
      fetchingTheirs.delete(key);
    }
  }

  // ── Lobby ────────────────────────────────────────────────
  /** Copies what the match and the lines say into what the views show. */
  function update() {
    if (!seat) return;
    const { match, room, mesh, link, cartridges } = seat;
    const { self } = room;
    lobby.isHost = match.host === self;
    lobby.isReady = match.ready;
    lobby.seats = Object.keys(room.players)
      .sort((a, b) => room.players[a]!.slot - room.players[b]!.slot)
      .map((id) => ({
        id,
        name: names.get(id) ?? "",
        isSelf: id === self,
        isHost: id === match.host,
        mismatch: match.mismatch(id),
        path: mesh.links.get(id)?.path ?? "silent",
        ping: mesh.links.get(id)?.rtt ?? null,
      }));
    if (link) void loadTheirGame(seat);
    const hasAll =
      !link ||
      lobby.seats.every(({ id }) => {
        const tag = match.gameOf(id);
        return tag !== null && cartridges.has(cartridgeKey(tag));
      });
    lobby.canReady = match.gameOf(self) !== null && hasAll;
    lobby.canStart = match.canStart() && hasAll;
    // Both saves have to be at the host before it can start a link.
    if (link && lobby.isHost && lobby.canReady && !match.ready) {
      match.setReady(true);
    }
    updateGame(seat);
  }

  function updateGame({ match, mesh, room }: Seat) {
    const before = game.phase;
    game.phase = match.phase;
    game.ended = match.ended;
    game.seat = match.seat;
    game.missing = match.missing.map((id) => ({
      name: names.get(id) ?? "",
      left: match.hasLeft(id),
    }));
    game.pausedBy =
      match.pausedBy === null ? null : (names.get(match.pausedBy) ?? "");
    game.savePending = match.savePending;
    const lines = [...mesh.links]
      .filter(([id]) => id in room.players || match.seats.includes(id))
      .map(([, line]) => line);
    game.path = lines.some(({ path }) => path === "silent")
      ? "silent"
      : lines.some(({ path }) => path === "relay")
        ? "relay"
        : "direct";
    const pings = lines.flatMap(({ rtt }) => (rtt === null ? [] : [rtt]));
    game.ping = pings.length ? Math.max(...pings) : null;
    if (match.phase !== "lobby" && step.value === "lobby") {
      step.value = "game";
      play();
    }
    if (match.phase === "playing" && before !== "playing") {
      onPlaying(match.machine!);
    }
  }

  function toggleReady() {
    wakeAudio();
    if (seat && lobby.canReady) seat.match.setReady(!seat.match.ready);
  }

  function start() {
    wakeAudio();
    if (!seat || !lobby.canStart) return;
    const options = Object.fromEntries(
      Object.entries(configStore.getEJSCoreOptions(soloCore.value)).map(
        ([key, value]) => [key, String(value)],
      ),
    );
    seat.match.start({ ...options, ...seat.core.options });
  }

  // ── Game ─────────────────────────────────────────────────
  function play() {
    const rom = input.rom.value!;
    layout.value = padLayout(seat!.core.core, rom.platform_slug);
    controls = new ControlReader(
      controlsFor(rom.id, configStore.getEJSControls(soloCore.value)),
      layout.value.analog,
    );
    stopTicker = startTicker((now) => {
      const match = seat?.match;
      if (!match) return;
      match.tick(now, () =>
        handsOff ? NEUTRAL : (controls?.read() ?? NEUTRAL),
      );
      draw(match);
    });
  }

  let drawn = -1;
  function draw({ machine, stats: now }: Match) {
    if (!canvas || !machine || !now || now.frame === drawn) return;
    drawn = now.frame;
    const picture = machine.picture();
    if (!picture) return;
    const { width, height } = picture;
    const { canvas: element } = canvas;
    if (element.width !== width || element.height !== height) {
      Object.assign(element, { width, height });
    }
    if ("canvas" in picture) canvas.drawImage(picture.canvas, 0, 0);
    else
      canvas.putImageData(new ImageData(picture.pixels, width, height), 0, 0);
  }

  function onPlaying(machine: Machine) {
    game.aspect = machine.aspect;
    if (context && !audio) {
      audio = new FrameAudio(context, machine.sampleRate);
      audio.setVolume(volume);
    }
  }

  /** Takes the starting save once a frame ran, as some cores only then report its real size. */
  function takeBaseline(machine: Machine) {
    if (baselined || !seat) return;
    baselined = true;
    const saves = machine.saves();
    const own = (seat.link ? saves[seat.match.seat] : saves[0]) ?? null;
    seat.battery.baseline(own);
    tracker.baseline(own);
  }

  /** The host's save as of the newest frame no later input can change. */
  function settledSave({ match }: Seat): Uint8Array<ArrayBuffer> | null {
    if (!match.ownsSave || !baselined) return null;
    let bytes: Uint8Array<ArrayBuffer> | null = null;
    match.atSettled((machine) => (bytes = machine.saves()[0] ?? null));
    return bytes;
  }

  async function store(battery: BatterySave, bytes: Uint8Array<ArrayBuffer>) {
    const outcome = await battery.write(bytes, screenshot());
    if (outcome === "synced") {
      backoff.reset();
      tracker.markUploaded(bytes);
      snackbar.show("success", t("play.save-synced"), {
        icon: "mdi-cloud-sync",
      });
    } else if (outcome) {
      backoff.failed();
      snackbar.show(
        outcome === "kept" ? "warning" : "error",
        t(
          outcome === "kept"
            ? "play.save-kept-for-later"
            : "play.save-not-kept",
        ),
      );
    }
  }

  async function screenshot(): Promise<ArrayBuffer | undefined> {
    const element = canvas?.canvas;
    if (!element?.width) return undefined;
    const blob = await new Promise<Blob | null>((resolve) =>
      element.toBlob(resolve),
    );
    return blob?.arrayBuffer();
  }

  useIntervalFn(() => {
    if (!seat || game.phase !== "playing" || !seat.match.ownsSave) return;
    const live = seat.match.machine?.saves()[0];
    if (!live || tracker.offer(live, performance.now()) !== "upload") return;
    if (!backoff.ready()) return;
    const bytes = settledSave(seat);
    if (bytes) void store(seat.battery, bytes);
  }, SAVE_POLL_MS);

  useIntervalFn(() => {
    if (!seat) return;
    const now = seat.match.stats;
    stats.value = now && { ...now };
    update();
  }, STATS_MS);

  useEventListener(window, "pagehide", () => {
    const bytes = seat && settledSave(seat);
    if (bytes) seat!.battery.writeOnUnload(bytes);
  });

  function wakeAudio() {
    try {
      context ??= new AudioContext();
      if (context.state === "suspended") void context.resume();
    } catch (cause) {
      console.error("Netplay plays without sound", cause);
    }
  }

  function setVolume(next: number) {
    volume = next;
    audio?.setVolume(next);
  }

  // ── Leaving ──────────────────────────────────────────────
  /** Leaves the room, storing this player's save first. */
  async function leave() {
    const at = seat;
    if (!at || leaving.value) {
      if (!at) {
        entry++;
        step.value = "browse";
      }
      return;
    }
    leaving.value = true;
    try {
      if (step.value === "game") {
        const own = settledSave(at);
        if (own) await store(at.battery, own);
        if (at.match.savePending) await untilAgreed(at);
        await at.battery.settled();
      }
    } finally {
      standUp();
      leaving.value = false;
      void refresh();
    }
  }

  async function untilAgreed({ match }: Seat) {
    const deadline = performance.now() + PACT_WAIT_MS;
    while (match.savePending && performance.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    if (match.savePending) {
      snackbar.warning(t("netplay.save-not-agreed"), { persist: true });
    }
  }

  function standUp() {
    const at = seat;
    seat = null;
    theirBackoff.reset();
    stopTicker?.();
    stopTicker = null;
    audio?.close();
    audio = null;
    controls = null;
    // The next stage opens at full volume with its menu closed.
    volume = 1;
    handsOff = false;
    canvas = null;
    drawn = -1;
    baselined = false;
    tracker = createSaveSyncTracker();
    progress.value = null;
    stats.value = null;
    step.value = "browse";
    lobby.seats = [];
    game.phase = "lobby";
    if (!at) return;
    at.match.leave();
    at.match.machine?.close();
    at.battery.close();
    setTimeout(() => {
      at.mesh.close();
      at.room.leave();
    }, GOODBYE_MS);
  }

  onScopeDispose(() => {
    standUp();
    void context?.close();
  });

  function createPeerConnection(): RTCPeerConnection | null {
    if (typeof RTCPeerConnection === "undefined") return null;
    try {
      return new RTCPeerConnection({
        iceServers: configStore.config.EJS_NETPLAY_ICE_SERVERS,
      });
    } catch (cause) {
      console.error("Netplay stays on the server's relay", cause);
      return null;
    }
  }

  async function thisDevice(): Promise<string | undefined> {
    const id = auth.user?.id;
    if (id == null) return undefined;
    try {
      return (await browserDeviceId(id)) ?? undefined;
    } catch (cause) {
      console.error("Registering this browser as a sync device failed", cause);
      return undefined;
    }
  }

  return {
    linkAvailable: computed(() => linkCore.value !== null),
    soloAvailable: computed(() => core.value !== null),
    maxPlayers: computed(() => maxPlayersFor(core.value)),
    experimental: computed(() => EXPERIMENTAL_CORES.has(core.value ?? "")),
    rooms,
    loadingRooms,
    step,
    error,
    progress,
    leaving,
    lobby,
    game,
    stats,
    layout,
    refresh,
    create,
    join,
    toggleReady,
    start,
    leave,
    pause: (paused: boolean) => seat?.match.pause(paused),
    playWithoutMissing: () => seat?.match.dropMissing(),
    setVolume,
    /** Stops reading the controls while a menu has them. */
    setHandsOff(off: boolean) {
      handsOff = off;
      controls?.reset();
    },
    attach(element: HTMLCanvasElement | null) {
      canvas = element?.getContext("2d") ?? null;
      drawn = -1;
    },
    usesKey: (code: number) => controls?.uses(code) ?? false,
    pressKey: (code: number) => {
      wakeAudio();
      return controls?.press(code) ?? false;
    },
    releaseKey: (code: number) => controls?.release(code),
    releaseAll: () => controls?.reset(),
    touch: (state: TouchState) => {
      wakeAudio();
      if (controls) Object.assign(controls.touch, state);
    },
  };
}

export type OnlinePlay = ReturnType<typeof useOnlinePlay>;

class EntryFailure extends Error {
  readonly reason: EntryError;

  constructor(reason: EntryError) {
    super(reason);
    this.reason = reason;
  }
}

function reasonOf(cause: unknown): EntryError {
  if (cause instanceof EntryFailure || cause instanceof RoomRefused) {
    return cause.reason;
  }
  console.error("Entering the netplay room failed", cause);
  return "unknown";
}

function tagOf({ romId, files, hash }: Cartridge): GameTag {
  return { romId, files, hash };
}
