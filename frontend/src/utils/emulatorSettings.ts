// What the Desktop emulators page decides, kept out of the view so it can be
// tested without mounting anything.
//
// The shell answers with structured facts: who decided, what runs, what the user
// picked. Its own `why` sentence is English and meant for logs, so the page
// builds the sentence it shows here, as a locale key and its parameters, and the
// view runs it through vue-i18n.

import type {
  EmulatorOption,
  PlatformEmulatorChoice,
  PlatformEmulatorOverview,
} from "@/types/rommNative";

export type StatusTone = "success" | "info" | "warning" | "neutral";

export interface Explanation {
  /** A key in the `settings` namespace. */
  key: string;
  params: Record<string, string>;
}

/** What to call an option: "PCSX2", or "RetroArch (snes9x)". Emulator and core
 *  names are proper names, so they are not translated. */
export function optionName(option: EmulatorOption): string {
  return option.core ? `${option.label} (${option.core})` : option.label;
}

/** The pick an option stands for, in the form the shell stores. */
export function choiceForOption(
  option: EmulatorOption,
): PlatformEmulatorChoice | null {
  if (option.kind === "retroarch" && option.core) {
    return { kind: "retroarch", core: option.core };
  }
  if (option.kind === "standalone" && option.emulatorId) {
    return { kind: "standalone", emulatorId: option.emulatorId };
  }
  return null;
}

function chosenOption(overview: PlatformEmulatorOverview) {
  return overview.options.find((option) => option.id === overview.chosen);
}

/** Whether the user's pick is waiting on something, so the launch is using
 *  another emulator in the meantime. */
function pickIsWaiting(overview: PlatformEmulatorOverview): boolean {
  return (
    overview.chosen !== null &&
    overview.selected !== null &&
    overview.selected.id !== overview.chosen
  );
}

/** Why this platform launches the way it does. */
export function explain(overview: PlatformEmulatorOverview): Explanation {
  const { selected } = overview;
  switch (overview.source) {
    case "config-row":
      // A row for this very platform leaves nothing to pick; a catch-all row
      // still leaves the platform's own options open.
      return overview.options.length === 0
        ? {
            key: "settings.desktop-emulators-why-config-row",
            params: { emulator: overview.rowLabel ?? "" },
          }
        : {
            key: "settings.desktop-emulators-why-catch-all",
            params: { emulator: overview.rowLabel ?? "" },
          };
    case "none":
      return { key: "settings.desktop-emulators-why-none", params: {} };
    case "chosen": {
      if (!selected) {
        return { key: "settings.desktop-emulators-why-none", params: {} };
      }
      if (pickIsWaiting(overview)) {
        const wanted = chosenOption(overview);
        return {
          key: "settings.desktop-emulators-why-chosen-waiting",
          params: {
            wanted: wanted ? optionName(wanted) : "",
            using: optionName(selected),
          },
        };
      }
      return {
        key: "settings.desktop-emulators-why-chosen",
        params: { emulator: optionName(selected) },
      };
    }
    case "auto": {
      if (!selected) {
        return { key: "settings.desktop-emulators-why-none", params: {} };
      }
      const emulator = optionName(selected);
      if (selected.kind === "standalone") {
        return {
          key: "settings.desktop-emulators-why-auto-standalone",
          params: { emulator },
        };
      }
      return {
        key:
          selected.availability === "downloadable"
            ? "settings.desktop-emulators-why-auto-core-download"
            : "settings.desktop-emulators-why-auto-core",
        params: { emulator },
      };
    }
  }
}

/** The status chip for a platform: what a press of Play would meet. */
export function statusOf(overview: PlatformEmulatorOverview): {
  key: string;
  tone: StatusTone;
} {
  if (overview.source === "config-row") {
    return { key: "settings.desktop-emulators-status-custom", tone: "neutral" };
  }
  const needsInstall = {
    key: "settings.desktop-emulators-status-needs-install",
    tone: "warning" as const,
  };
  if (overview.source === "none" || !overview.selected) return needsInstall;
  // A pick that is not installed leaves the launch on something else, but the
  // platform is still waiting on the thing the user asked for.
  if (pickIsWaiting(overview)) return needsInstall;
  switch (overview.selected.availability) {
    case "installed":
      return {
        key: "settings.desktop-emulators-status-ready",
        tone: "success",
      };
    case "downloadable":
      return {
        key: "settings.desktop-emulators-status-downloads",
        tone: "info",
      };
    case "missing":
      return needsInstall;
  }
}

export function needsAttention(overview: PlatformEmulatorOverview): boolean {
  return statusOf(overview).tone === "warning";
}

/** Whether the platform departs from Auto: a pick, or a row in the config file. */
export function isCustomized(overview: PlatformEmulatorOverview): boolean {
  return overview.source === "chosen" || overview.source === "config-row";
}

/** The locale key for what an option's availability means, when it is worth
 *  saying: an installed option needs no note. */
export function availabilityKey(option: EmulatorOption): string | null {
  switch (option.availability) {
    case "installed":
      return null;
    case "downloadable":
      return "settings.desktop-emulators-availability-downloadable";
    case "missing":
      return "settings.desktop-emulators-availability-missing";
  }
}
