import { defineStore } from "pinia";
import type { HeartbeatResponse } from "@/__generated__";
import i18n from "@/locales";
import api from "@/services/api";
import storeConfig from "./config";

export type Heartbeat = HeartbeatResponse;
export type MetadataOption = {
  name: string;
  value: string;
  logo_path: string;
  disabled: string;
};

const defaultHeartbeat: Heartbeat = {
  SYSTEM: {
    VERSION: "0.0.0",
    GIT_BRANCH: null,
    SHOW_SETUP_WIZARD: false,
  },
  METADATA_SOURCES: {
    ANY_SOURCE_ENABLED: false,
    IGDB_API_ENABLED: false,
    SS_API_ENABLED: false,
    SS_DEV_CREDENTIALS_SET: false,
    MOBY_API_ENABLED: false,
    RA_API_ENABLED: false,
    STEAMGRIDDB_API_ENABLED: false,
    LAUNCHBOX_API_ENABLED: false,
    PLAYMATCH_API_ENABLED: false,
    HASHEOUS_API_ENABLED: false,
    TGDB_API_ENABLED: false,
    FLASHPOINT_API_ENABLED: false,
    HLTB_API_ENABLED: false,
    DEMOZOO_API_ENABLED: false,
    POUET_API_ENABLED: false,
    CSDB_API_ENABLED: false,
    STEAM_API_ENABLED: false,
    GOG_API_ENABLED: false,
    STEAM_LIBRARY_ENABLED: false,
    ARCADEDB_API_ENABLED: false,
    IFDB_API_ENABLED: false,
    LIBRETRO_API_ENABLED: false,
  },
  FILESYSTEM: {
    FS_PLATFORMS: [],
    FS_PLATFORM_SLUGS: {},
    TITLE_ID_EXTRACTION_ENABLED: false,
  },
  EMULATION: {
    DISABLE_EMULATOR_JS: false,
    DISABLE_RUFFLE_RS: false,
    DISABLE_JSDOS: false,
    DISABLE_PICO8: false,
    DISABLE_EASYRPG: false,
    DISABLE_PARCHMENT: false,
    EJS_CORES: {},
    EJS_NIGHTLY_CORES: {},
    ROLLBACK_CORES: {},
    LINK_CORES: {},
  },
  FRONTEND: {
    DISABLE_USERPASS_LOGIN: false,
    DISABLE_LOGS_VIEWER: false,
    YOUTUBE_BASE_URL: "https://www.youtube.com",
  },
  OIDC: {
    ENABLED: false,
    AUTOLOGIN: false,
    PROVIDER: "",
    RP_INITIATED_LOGOUT: false,
  },
  NOTIFICATIONS: {
    EMAIL_ENABLED: false,
    EMAILS_RESET_LINKS: false,
  },
  DEVICE_INSTALL: {
    ENABLED: false,
    EXCLUDED_PLATFORM_SLUGS: [],
  },
  CONVERTO: {
    ENABLED: false,
  },
  SAVE_SYNC: {
    SNAPSHOT_RETENTION: 10,
    SNAPSHOT_BRANCH_LIFETIME_DAYS: 30,
  },
  ROM_PATCHER: {
    SUPPORTED_EXTENSIONS: [],
    ARCHIVE_EXTENSIONS: [],
  },
  TASKS: {
    ENABLE_SCHEDULED_RESCAN: false,
    SCHEDULED_RESCAN_CRON: "",
    ENABLE_SCHEDULED_UPDATE_SWITCH_TITLEDB: false,
    SCHEDULED_UPDATE_SWITCH_TITLEDB_CRON: "",
    ENABLE_SCHEDULED_UPDATE_LAUNCHBOX_METADATA: false,
    SCHEDULED_UPDATE_LAUNCHBOX_METADATA_CRON: "",
    ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP: false,
    SCHEDULED_CONVERT_IMAGES_TO_WEBP_CRON: "",
  },
};

export default defineStore("heartbeat", {
  state: () => ({
    value: { ...defaultHeartbeat },
    // Whether the backend is currently healthy. Optimistic by default so the
    // offline UI never flashes before the first request resolves. The
    // heartbeat is the authoritative health check: a 5xx or a missing response
    // (ERR_NETWORK / timeout) means the backend is down/broken; a 4xx still
    // means it's alive (auth / validation). Consumed by the v2 offline banner
    // and by the router guard so a broken backend isn't mistaken for "logged
    // out, setup already done".
    connected: true,
    // Whether a heartbeat response was ever applied. The defaults above read
    // as "everything off", so a consumer that draws a conclusion from a flag
    // being false has to know the flag came from the backend.
    loaded: false,
  }),

  actions: {
    async fetchHeartbeat(options?: { timeout?: number }): Promise<Heartbeat> {
      try {
        const response = await api.get("/heartbeat", options);
        this.value = { ...this.value, ...response.data };
        this.connected = true;
        this.loaded = true;
        return this.value;
      } catch (error) {
        // 5xx or no response (network/timeout) → backend is down/broken.
        // 4xx → backend is alive (auth/validation), so still "connected".
        const status = (error as { response?: { status?: number } }).response
          ?.status;
        const nowConnected = status !== undefined && status < 500;
        // Log only a genuine breakage, and only on the connected→disconnected
        // transition: this heartbeat polls every few seconds while offline, so
        // logging every failure would bury actionable errors. A 4xx is a
        // healthy backend, not an error worth reporting here.
        if (!nowConnected && this.connected) {
          console.error("Error fetching heartbeat: ", error);
        }
        this.connected = nowConnected;
        return this.value;
      }
    },

    setConnected(value: boolean) {
      this.connected = value;
    },

    async fetchMetadataHeartbeat(source: string): Promise<boolean> {
      try {
        const response = await api.get(`/heartbeat/metadata/${source}`);
        return response.data;
      } catch (error) {
        console.error("Error fetching metadata heartbeat: ", error);
        return false;
      }
    },

    getAllMetadataOptions(): MetadataOption[] {
      return [
        {
          name: "IGDB",
          value: "igdb",
          logo_path: "/assets/scrapers/igdb.png",
          disabled: !this.value.METADATA_SOURCES?.IGDB_API_ENABLED
            ? i18n.global.t("scan.api-key-missing")
            : "",
        },
        {
          name: "Hasheous",
          value: "hasheous",
          logo_path: "/assets/scrapers/hasheous.png",
          disabled: !this.value.METADATA_SOURCES?.HASHEOUS_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "Playmatch",
          value: "playmatch",
          logo_path: "/assets/scrapers/playmatch.png",
          disabled: !this.value.METADATA_SOURCES?.PLAYMATCH_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "Screenscraper",
          value: "ss",
          logo_path: "/assets/scrapers/ss.png",
          disabled: !this.value.METADATA_SOURCES?.SS_API_ENABLED
            ? i18n.global.t("scan.api-key-missing")
            : "",
        },
        {
          name: "Mobygames",
          value: "moby",
          logo_path: "/assets/scrapers/moby.png",
          disabled: !this.value.METADATA_SOURCES?.MOBY_API_ENABLED
            ? i18n.global.t("scan.api-key-missing")
            : "",
        },
        {
          name: "RetroAchievements",
          value: "ra",
          logo_path: "/assets/scrapers/ra.png",
          disabled: !this.value.METADATA_SOURCES?.RA_API_ENABLED
            ? i18n.global.t("scan.api-key-missing")
            : "",
        },
        {
          name: "Launchbox",
          value: "launchbox",
          logo_path: "/assets/scrapers/launchbox.png",
          disabled: !this.value.METADATA_SOURCES?.LAUNCHBOX_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "Flashpoint",
          value: "flashpoint",
          logo_path: "/assets/scrapers/flashpoint.png",
          disabled: !this.value.METADATA_SOURCES?.FLASHPOINT_API_ENABLED
            ? i18n.global.t("scan.api-key-missing")
            : "",
        },
        {
          name: "HowLongToBeat",
          value: "hltb",
          logo_path: "/assets/scrapers/hltb.png",
          disabled: !this.value.METADATA_SOURCES?.HLTB_API_ENABLED
            ? i18n.global.t("scan.api-key-missing")
            : "",
        },
        {
          name: "Demozoo",
          value: "demozoo",
          logo_path: "/assets/scrapers/demozoo.png",
          disabled: !this.value.METADATA_SOURCES?.DEMOZOO_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "Pouët",
          value: "pouet",
          logo_path: "/assets/scrapers/pouet.png",
          disabled: !this.value.METADATA_SOURCES?.POUET_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "CSDb",
          value: "csdb",
          logo_path: "/assets/scrapers/csdb.png",
          disabled: !this.value.METADATA_SOURCES?.CSDB_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "Steam",
          value: "steam",
          logo_path: "/assets/scrapers/steam.png",
          disabled: !this.value.METADATA_SOURCES?.STEAM_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "GOG",
          value: "gog",
          logo_path: "/assets/scrapers/gog.png",
          disabled: !this.value.METADATA_SOURCES?.GOG_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "Arcade Database",
          value: "arcadedb",
          logo_path: "/assets/scrapers/arcadedb.png",
          disabled: !this.value.METADATA_SOURCES?.ARCADEDB_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "IFDB",
          value: "ifdb",
          logo_path: "/assets/scrapers/ifdb.png",
          disabled: !this.value.METADATA_SOURCES?.IFDB_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
        {
          name: "SteamGridDB",
          value: "sgdb",
          logo_path: "/assets/scrapers/sgdb.png",
          disabled: !this.value.METADATA_SOURCES?.STEAMGRIDDB_API_ENABLED
            ? i18n.global.t("scan.api-key-missing")
            : "",
        },
        {
          name: "ES-DE (gamelist.xml)",
          value: "gamelist",
          logo_path: "/assets/scrapers/esde.png",
          disabled: "",
        },
        {
          name: "Libretro",
          value: "libretro",
          logo_path: "/assets/scrapers/libretro.png",
          disabled: !this.value.METADATA_SOURCES?.LIBRETRO_API_ENABLED
            ? i18n.global.t("scan.disabled-by-admin")
            : "",
        },
      ];
    },
    getEnabledMetadataOptions(): MetadataOption[] {
      return this.getAllMetadataOptions().filter((s) => !s.disabled);
    },
    getMetadataOptionsByPriority(): MetadataOption[] {
      const allOptions = this.getAllMetadataOptions();
      const { config } = storeConfig();
      const priority = config.SCAN_METADATA_PRIORITY || [];

      // Create a map for quick lookup
      const optionsMap = new Map(
        allOptions.map((option) => [option.value, option]),
      );

      // Get options in priority order
      const priorityOrdered = priority
        .map((value: string) => optionsMap.get(value))
        .filter(Boolean) as MetadataOption[];

      // Add remaining options that weren't in priority list
      const remaining = allOptions.filter(
        (option) => !priority.includes(option.value),
      );

      return [...priorityOrdered, ...remaining];
    },
    reset() {},
  },
});
