import type { Page } from "@playwright/test";
import type { Pinia } from "pinia";
import { STORAGE_STATE } from "../../support/auth";
import { gotoHydrated } from "../../support/navigation";
import { expect, test } from "../../support/test";

// Phone and small tablet widths, down to the narrowest supported.
const WIDTHS = [320, 360, 390, 430, 600, 768];

/** Put a scan, two conversions and a playing track in the header at once,
 *  which no seeded backend can hold still. */
async function fillHeader(page: Page) {
  await page.evaluate(() => {
    const root = document.querySelector("#app") as Element & {
      __vue_app__: { config: { globalProperties: { $pinia: Pinia } } };
    };
    const { state } = root.__vue_app__.config.globalProperties.$pinia;
    const track = (fileId: number) => ({
      romId: 1,
      fileId,
      fileName: `${fileId}.mp3`,
      url: "",
    });
    Object.assign(state.value.scanning!, {
      scanning: true,
      scanStats: { scanned_roms: 108888, total_roms: 188888 },
    });
    Object.assign(state.value.v2FormatConversions!, {
      conversions: ["a", "b"].map((href) => ({
        href,
        romId: 1,
        romName: href,
        format: "chd",
      })),
    });
    Object.assign(state.value.soundtrackPlayer!, {
      track: track(2),
      playlist: [track(1), track(2), track(3)],
    });
  });
}

test.describe("crowded header", () => {
  test.use({ storageState: STORAGE_STATE.admin });

  for (const width of WIDTHS) {
    test(`keeps every control reachable at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await gotoHydrated(page, "/platforms");
      await fillHeader(page);

      const header = page.getByRole("banner");
      const controls = [
        header.getByRole("link", { name: "Scanning library" }),
        header.getByRole("button", { name: "2 downloads converting" }),
        header.getByRole("button", { name: "Soundtrack player" }),
        header.getByRole("button", { name: "Previous track" }),
        header.getByRole("button", { name: "Play", exact: true }),
        header.getByRole("button", { name: "Next track" }),
        header.getByRole("button", { name: /^Account menu/ }),
      ];
      for (const control of controls) {
        await expect(control).toBeInViewport({ ratio: 1 });
        // A trial click fails when another element covers the control.
        await control.click({ trial: true });
      }
    });
  }
});
