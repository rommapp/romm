import type { Page } from "@playwright/test";
import type { Pinia } from "pinia";
import { STORAGE_STATE } from "../../support/auth";
import { gotoHydrated } from "../../support/navigation";
import { expect, test } from "../../support/test";

// Phone and small tablet widths, down to the narrowest supported, split by
// whether the header leaves the collapsed page title enough room to show.
const CRAMPED_WIDTHS = [320, 360, 390, 600];
const ROOMY_WIDTHS = [430, 768];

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

/** Fill the header, then scroll until a long page title collapses into it. */
async function openCrowdedHeader(page: Page, width: number) {
  // Short enough that the page heading can scroll out of view.
  await page.setViewportSize({ width, height: 360 });
  await gotoHydrated(page, "/platforms");
  await fillHeader(page);

  const header = page.getByRole("banner");
  // The title is decorative (aria-hidden), so it has no role to select by.
  const title = header.locator(".r-nav__title-text");
  // Scrolling needs the platform tiles to give the page its height.
  await expect(page.getByRole("main").getByRole("link").first()).toBeVisible();
  await page.mouse.wheel(0, 2000);
  await expect(title).toHaveText("Platforms");
  // No seeded page has a title long enough to need truncating.
  await title.evaluate((el) => {
    el.textContent = "A very long collapsed page title ".repeat(4);
  });

  const scan = header.getByRole("link", { name: "Scanning library" });
  const controls = [
    scan,
    header.getByRole("button", { name: "2 downloads converting" }),
    header.getByRole("button", { name: "Soundtrack player" }),
    header.getByRole("button", { name: "Previous track" }),
    header.getByRole("button", { name: "Play", exact: true }),
    header.getByRole("button", { name: "Next track" }),
    header.getByRole("button", { name: /^Account menu/ }),
  ];
  return { title, scan, controls };
}

async function expectReachable(
  controls: Awaited<ReturnType<typeof openCrowdedHeader>>["controls"],
) {
  for (const control of controls) {
    await expect(control).toBeInViewport({ ratio: 1 });
    // A trial click fails when another element covers the control.
    await control.click({ trial: true });
  }
}

test.describe("crowded header", () => {
  test.use({ storageState: STORAGE_STATE.admin });

  for (const width of CRAMPED_WIDTHS) {
    test(`keeps controls reachable and drops the title at ${width}px`, async ({
      page,
    }) => {
      const { title, controls } = await openCrowdedHeader(page, width);

      await expectReachable(controls);
      await expect(title).toBeHidden();
    });
  }

  for (const width of ROOMY_WIDTHS) {
    test(`keeps controls reachable beside the title at ${width}px`, async ({
      page,
    }) => {
      const { title, scan, controls } = await openCrowdedHeader(page, width);

      await expectReachable(controls);
      await expect(title).toBeVisible();
      const titleBox = (await title.boundingBox())!;
      const scanBox = (await scan.boundingBox())!;
      expect(titleBox.x + titleBox.width).toBeLessThanOrEqual(scanBox.x);
    });
  }
});
