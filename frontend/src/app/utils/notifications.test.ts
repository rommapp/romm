import { createPinia, setActivePinia } from "pinia";
import { beforeAll, describe, expect, it } from "vitest";
import type { NotificationKind, NotificationSchema } from "@/__generated__";
import { ROUTES } from "@/app/plugins/routeNames";
import storeAuth from "@/app/stores/auth";
import { describeNotification } from "@/app/utils/notifications";
import { makeNotification } from "@/app/utils/notifications.fixtures";
import { STEAM_LIBRARY_SYNC_TASK } from "@/app/utils/tasks";
import { userFixture } from "@/app/utils/user.fixtures";
import { loadLocale } from "@/locales";

function notification(
  kind: NotificationKind | string,
  data: NotificationSchema["data"] = {},
): NotificationSchema {
  return makeNotification({ kind, data });
}

beforeAll(async () => {
  await loadLocale("en_US");
});

describe("describeNotification", () => {
  it("counts the games a scan added", () => {
    const view = describeNotification(
      notification("scan_completed", { new_roms: 3 }),
    );

    expect(view.title).toBe("Scan completed");
    expect(view.body).toBe("3 new games");
    expect(view.to).toEqual({ name: ROUTES.SCAN });
  });

  it("says so when a scan added nothing", () => {
    const view = describeNotification(
      notification("scan_completed", { new_roms: 0 }),
    );

    expect(view.body).toBe("No new games");
  });

  it("leaves scan toasts to the scan's own live events", () => {
    expect(describeNotification(notification("scan_completed")).toast).toBe(
      false,
    );
    expect(describeNotification(notification("scan_failed")).toast).toBe(false);
  });

  it("shows why a task failed", () => {
    const view = describeNotification(
      notification("task_failed", {
        task: "cleanup_missing_roms",
        title: "Cleanup Missing ROMs",
        error: "disk full",
      }),
    );

    expect(view.title).toBe("Cleanup Missing ROMs failed");
    expect(view.body).toBe("disk full");
    expect(view.toast).toBe(true);
  });

  it("opens the reader's own profile for a Steam library sync", () => {
    setActivePinia(createPinia());
    storeAuth().setCurrentUser(userFixture({ id: 5 }));

    const view = describeNotification(
      notification("task_completed", {
        task: STEAM_LIBRARY_SYNC_TASK,
        title: "Steam library sync",
      }),
    );

    expect(view.to).toEqual({
      name: ROUTES.USER_PROFILE,
      params: { user: 5 },
    });
  });

  it("links an ended stream to its game and carries the admin's reason", () => {
    const view = describeNotification(
      notification("streaming_session_ended", {
        rom_id: 42,
        rom_name: "Metroid",
        reason: "maintenance",
      }),
    );

    expect(view.title).toBe("Your stream of Metroid was ended");
    expect(view.body).toBe("maintenance");
    expect(view.to).toEqual({ name: ROUTES.ROM, params: { rom: 42 } });
  });

  it("names the new role in the reader's language", () => {
    const view = describeNotification(
      notification("role_changed", { role: "admin" }),
    );

    expect(view.title).toBe("Your role is now Admin");
  });

  it("points a turned-off channel back at the channels tab", () => {
    const view = describeNotification(
      notification("channel_disabled", {
        name: "Discord",
        error: "discord.com answered 404",
      }),
    );

    expect(view.title).toBe("Discord was turned off");
    expect(view.body).toBe("discord.com answered 404");
    expect(view.to).toEqual({
      name: ROUTES.NOTIFICATIONS,
      query: { tab: "channels" },
    });
  });

  it("names the game and device an install landed on", () => {
    const view = describeNotification(
      notification("device_install_completed", {
        rom_id: 7,
        rom_name: "Zelda",
        device_name: "Thor",
        status: "done",
      }),
    );

    expect(view.title).toBe("Zelda was added to downloads on Thor");
    expect(view.to).toEqual({ name: ROUTES.ROM, params: { rom: 7 } });
  });

  it("tells an already installed game apart from a new download", () => {
    const view = describeNotification(
      notification("device_install_completed", {
        rom_name: "Zelda",
        device_name: "Thor",
        status: "already_installed",
      }),
    );

    expect(view.title).toBe("Zelda is already installed on Thor");
  });

  it("carries the device's reason for a failed install", () => {
    const view = describeNotification(
      notification("device_install_failed", {
        rom_name: "Zelda",
        status: "failed",
        reason: "no emulator for this platform",
      }),
    );

    expect(view.title).toBe("Zelda could not be installed on your device");
    expect(view.body).toBe("no emulator for this platform");
  });

  it("shows a custom notification with its own content", () => {
    const view = describeNotification({
      ...notification("argosy.sync_done"),
      title: "Sync finished",
      body: "12 saves uploaded",
      link: "/rom/12",
      icon: "mdi-sync",
    });

    expect(view).toEqual({
      icon: "mdi-sync",
      title: "Sync finished",
      body: "12 saves uploaded",
      to: "/rom/12",
      toast: true,
    });
  });

  it("never links outside RomM", () => {
    const view = describeNotification({
      ...notification("custom", {}),
      title: "Hi",
      link: "//evil.example/login",
    });

    expect(view.to).toBeNull();
  });

  it("still renders a kind this client doesn't know", () => {
    const view = describeNotification(notification("from_the_future"));

    expect(view.title).toBe("New notification");
    expect(view.icon).toBe("mdi-information-outline");
    expect(view.to).toBeNull();
  });
});
