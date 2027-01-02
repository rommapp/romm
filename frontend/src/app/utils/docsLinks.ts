// Every page or section of docs.romm.app the UI links to. The Docs Links
// workflow checks that each target exists (scripts/checkDocsLinks.ts).
import type { MetadataProviderKey } from "./metadataProviderGroups";

// Docs are published once per minor release, so only `latest` always exists.
const DOCS_BASE_URL = "https://docs.romm.app/latest/";

type ProviderTopic = `provider-${MetadataProviderKey}`;

const PROVIDER_PATHS = {
  "provider-igdb": "getting-started/metadata-providers/#igdb",
  "provider-ss": "getting-started/metadata-providers/#screenscraper",
  "provider-moby": "getting-started/metadata-providers/#mobygames",
  "provider-launchbox": "getting-started/metadata-providers/#launchbox",
  "provider-flashpoint": "getting-started/metadata-providers/#flashpoint",
  "provider-steam": "getting-started/metadata-providers/#steam",
  "provider-gog": "getting-started/metadata-providers/#gog",
  "provider-arcadedb": "getting-started/metadata-providers/#arcade-database",
  "provider-ifdb": "getting-started/metadata-providers/#ifdb",
  "provider-gamelist": "getting-started/metadata-providers/#es-de-gamelistxml",
  "provider-libretro": "reference/configuration-file/#scanpriorityartwork",
  "provider-demozoo":
    "getting-started/metadata-providers/#demozoo-pouet-and-csdb",
  "provider-pouet":
    "getting-started/metadata-providers/#demozoo-pouet-and-csdb",
  "provider-csdb": "getting-started/metadata-providers/#demozoo-pouet-and-csdb",
  "provider-ra": "getting-started/metadata-providers/#retroachievements",
  "provider-sgdb": "getting-started/metadata-providers/#steamgriddb",
  "provider-hltb": "getting-started/metadata-providers/#howlongtobeat",
  "provider-hasheous": "getting-started/metadata-providers/#hasheous",
  "provider-playmatch": "getting-started/metadata-providers/#playmatch",
} as const satisfies Record<ProviderTopic, string>;

/** Paths under the docs root, by topic. */
export const DOCS_PATHS = {
  ...PROVIDER_PATHS,
  achievements: "using/retroachievements/",
  "artwork-overrides":
    "reference/configuration-file/#scanprioritycover-scanpriorityscreenshot-scanprioritymanual",
  "artwork-priority": "reference/configuration-file/#scanpriorityartwork",
  "audit-log": "administration/audit-log/",
  "boxart-style":
    "getting-started/metadata-providers/#boxart-styles-and-media-types",
  "client-api-tokens": "developers/client-api-tokens/",
  collections: "using/collections/",
  "controller-debug": "using/controllers/#testing-a-controller",
  "conversion-enable":
    "administration/library-conversion/#enabling-rom-converto",
  "conversion-formats": "administration/library-conversion/#library-formats",
  "conversion-on-download":
    "administration/library-conversion/#download-conversion",
  devices: "using/devices/#managing-devices",
  "excluded-files": "reference/configuration-file/#exclude",
  "firmware-missing": "administration/firmware-management/#missing-firmware",
  firmware: "administration/firmware-management/",
  "folder-mappings": "reference/configuration-file/#systemplatforms",
  "game-files": "getting-started/folder-structure/#multi-file-games",
  "gamelist-export": "reference/exports/#gamelistxml-es-debatoceraretrobat",
  "home-widgets": "using/home-widgets/",
  "install-3ds-qr": "using/downloads/#nintendo-3ds-direct-install",
  "install-on-device": "using/devices/#install-on-device",
  jukebox: "using/jukebox/#playback",
  "language-priority": "reference/configuration-file/#scanprioritylanguage",
  languages: "using/languages/",
  "link-retroachievements": "using/retroachievements/#linking-your-account",
  "locked-fields": "using/locked-fields/",
  logs: "administration/observability/#in-app-logs-viewer",
  "memory-cards": "using/emulator-streaming/#memory-cards",
  "metadata-priority": "reference/configuration-file/#scanprioritymetadata",
  "metadata-providers": "getting-started/metadata-providers/",
  notes: "using/notes/",
  "notification-apprise": "using/notifications/#apprise",
  "notification-channels": "using/notifications/#channels",
  "notification-email": "using/notifications/#email",
  "notification-events": "using/notifications/#what-sends-a-notification",
  "notification-webhook": "using/notifications/#webhook",
  parchment: "using/in-browser-play/parchment/",
  "parental-controls": "administration/parental-controls/",
  "pegasus-export": "reference/exports/#pegasus",
  "permission-groups": "administration/users-and-roles/#permission-groups",
  "permission-overrides": "administration/users-and-roles/#per-user-overrides",
  "physical-games": "using/physical-games/",
  "region-priority": "reference/configuration-file/#scanpriorityregion",
  "rom-patcher": "using/rom-patcher/",
  "save-channels": "using/saves-and-states/#channels-and-snapshots",
  "save-data": "using/saves-and-states/",
  "save-slots": "using/saves-and-states/#slots",
  "scan-media": "reference/configuration-file/#scanmedia",
  "scan-modes": "administration/scanning-and-watcher/#scan-modes",
  "scheduled-tasks": "administration/scheduled-tasks/",
  "send-notification": "using/notifications/#sending-notifications",
  "smart-collection-filters": "using/smart-collections/#how-filters-work",
  "smart-collections": "using/smart-collections/",
  streaming: "using/emulator-streaming/#administration",
  users: "administration/users-and-roles/#creating-users",
  "virtual-collection-groups": "using/virtual-collections/#what-gets-grouped",
  "virtual-collections": "using/virtual-collections/",
} as const satisfies Record<string, string>;

export type DocsTopic = keyof typeof DOCS_PATHS;

export function docsUrl(topic: DocsTopic): string {
  return DOCS_BASE_URL + DOCS_PATHS[topic];
}
