import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, spyOn, userEvent, waitFor, within } from "storybook/test";
import { RButton } from "@/lib/primitives/RButton";
import { LOCKED_PDF } from "./RPdfViewer.fixtures";
import RPdfViewer from "./RPdfViewer.vue";

/** A document of plain pages, each with its number as text. */
function textPdf(pages: number): string {
  const kids = Array.from({ length: pages }, (_, n) => `${4 + n * 2} 0 R`);
  const objects = [
    "<</Type/Catalog/Pages 2 0 R>>",
    `<</Type/Pages/Count ${pages}/Kids[${kids.join(" ")}]>>`,
    "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ...kids.flatMap((_, n) => {
      const text = `BT /F1 36 Tf 72 700 Td (Manual page ${n + 1}) Tj ET`;
      return [
        `<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 3 0 R>>>>/Contents ${5 + n * 2} 0 R>>`,
        `<</Length ${text.length}>>stream\n${text}\nendstream`,
      ];
    }),
  ];
  // Without a cross-reference table PDF.js finds the objects by scanning.
  const body = objects.map(
    (object, n) => `${n + 1} 0 obj\n${object}\nendobj\n`,
  );
  return btoa(`%PDF-1.5\n${body.join("")}trailer<</Root 1 0 R>>\n%%EOF`);
}

// The first document also starts the worker.
const SLOW = { timeout: 10_000 };

/** Whether the first page shows any ink. */
function isDrawn(root: HTMLElement): boolean {
  const canvas = root.querySelector<HTMLCanvasElement>(".page canvas");
  const pixels = canvas
    ?.getContext("2d")
    ?.getImageData(0, 0, canvas.width, canvas.height).data;
  // Red is low and alpha is full; an untouched canvas is transparent.
  return (
    pixels?.some(
      (red, n) => n % 4 === 0 && red < 64 && pixels[n + 3] === 255,
    ) ?? false
  );
}

const meta: Meta<typeof RPdfViewer> = {
  title: "Media/RPdfViewer",
  component: RPdfViewer,
  args: { assetsUrl: "/assets/pdfjs" },
  render: (args) => ({
    components: { RPdfViewer },
    setup: () => ({ args }),
    template: `<div style="height: 600px; background: var(--r-color-bg-elevated)"><RPdfViewer v-bind="args" /></div>`,
  }),
};
export default meta;

type Story = StoryObj<typeof RPdfViewer>;

export const Paging: Story = {
  args: {
    src: `data:application/pdf;base64,${textPdf(5)}`,
  },
  play: async ({ canvasElement }) => {
    await waitFor(() => expect(isDrawn(canvasElement)).toBe(true), SLOW);
    const canvas = within(canvasElement);
    const page = await canvas.findByRole("spinbutton");
    await canvas.findByText("/ 5", {}, SLOW);

    await userEvent.click(canvas.getByRole("button", { name: "Next page" }));
    await waitFor(() => expect(page).toHaveValue(2));
    await userEvent.click(canvas.getByRole("button", { name: "Last page" }));
    await waitFor(() => expect(page).toHaveValue(5));

    await userEvent.click(canvas.getByRole("button", { name: "Search" }));
    await userEvent.type(canvas.getByRole("textbox"), "manual page 3");
    await waitFor(() => expect(page).toHaveValue(3));
    await expect(canvas.getByText("1 / 1")).toBeVisible();
  },
};

export const SearchOptions: Story = {
  args: { src: `data:application/pdf;base64,${textPdf(12)}` },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("/ 12", {}, SLOW);
    await userEvent.click(canvas.getByRole("button", { name: "Search" }));

    // Pages 1, 10, 11 and 12 start with these letters; only page 1 has the word.
    await userEvent.type(canvas.getByRole("textbox"), "page 1");
    await canvas.findByText("1 / 4", {}, SLOW);
    const wholeWords = canvas.getByRole("button", { name: "Whole words" });
    await userEvent.click(wholeWords);
    await canvas.findByText("1 / 1", {}, SLOW);
    await expect(wholeWords).toHaveAttribute("aria-pressed", "true");

    await userEvent.clear(canvas.getByRole("textbox"));
    await userEvent.type(canvas.getByRole("textbox"), "MANUAL");
    await canvas.findByText("1 / 12", {}, SLOW);
    await userEvent.click(canvas.getByRole("button", { name: "Match case" }));
    await canvas.findByText("No results", {}, SLOW);
  },
};

export const ZoomKeys: Story = {
  args: { src: `data:application/pdf;base64,${textPdf(1)}` },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await waitFor(() => expect(isDrawn(canvasElement)).toBe(true), SLOW);
    const width = () =>
      canvasElement.querySelector(".page")!.getBoundingClientRect().width;
    const fitted = width();

    canvasElement.querySelector<HTMLElement>(".r-pdfv__pages")!.focus();
    await userEvent.keyboard("{Control>}={/Control}");
    await waitFor(() => expect(width()).toBeGreaterThan(fitted));
    await userEvent.keyboard("{Control>}0{/Control}");
    await waitFor(() => expect(width()).toBe(fitted));
    await userEvent.keyboard("{Control>}-{/Control}");
    await waitFor(() => expect(width()).toBeLessThan(fitted));
    await expect(canvas.getByRole("spinbutton")).toHaveValue(1);
  },
};

export const Printing: Story = {
  args: { src: `data:application/pdf;base64,${textPdf(3)}` },
  play: async ({ canvasElement }) => {
    const print = spyOn(window, "print").mockImplementation(() => {});
    const canvas = within(canvasElement);
    await canvas.findByText("/ 3", {}, SLOW);

    await userEvent.click(canvas.getByRole("button", { name: "Print" }));
    await waitFor(() => expect(print).toHaveBeenCalledOnce(), SLOW);
    await expect(document.querySelectorAll(".r-pdf-print img")).toHaveLength(3);

    window.dispatchEvent(new Event("afterprint"));
    await expect(document.querySelector(".r-pdf-print")).toBeNull();
    await canvas.findByRole("button", { name: "Print" });
  },
};

export const PageStrip: Story = {
  args: { src: `data:application/pdf;base64,${textPdf(1200)}` },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("/ 1200", {}, SLOW);
    await userEvent.click(
      canvas.getByRole("button", { name: "Toggle sidebar" }),
    );
    const strip = within(await canvas.findByRole("navigation"));
    await strip.findByRole("button", { name: "Page 1" });

    // Only the thumbnails near the view exist, wherever the reader goes.
    await userEvent.click(canvas.getByRole("button", { name: "Last page" }));
    const last = await strip.findByRole("button", { name: "Page 1200" });
    await expect(last).toHaveAttribute("aria-current", "page");
    await expect(strip.getAllByRole("button").length).toBeLessThan(20);

    await userEvent.click(strip.getByRole("button", { name: "Page 1198" }));
    await waitFor(() =>
      expect(canvas.getByRole("spinbutton")).toHaveValue(1198),
    );
  },
};

export const PhoneToolbar: Story = {
  args: {
    src: `data:application/pdf;base64,${textPdf(1)}`,
  },
  globals: { viewport: { value: "rommPhoneXs" } },
  render: (args) => ({
    components: { RButton, RPdfViewer },
    setup: () => ({ args }),
    template: `<div style="height: 600px; background: var(--r-color-bg-elevated)">
      <RPdfViewer v-bind="args">
        <template #actions>
          <RButton variant="text" size="small" icon="mdi-cloud-download-outline" aria-label="Refresh" />
          <RButton variant="text" size="small" color="danger" icon="mdi-delete-outline" aria-label="Delete" />
        </template>
      </RPdfViewer>
    </div>`,
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText("/ 1", {}, SLOW);

    // The tools that act on the document share a row.
    const rows = ["Zoom in", "Print", "Download", "Delete"].map((name) => {
      const tool =
        canvas.queryByRole("button", { name }) ??
        canvas.getByRole("link", { name });
      return tool.getBoundingClientRect().top;
    });
    await expect(new Set(rows).size).toBe(1);
  },
};

export const Password: Story = {
  args: { src: `data:application/pdf;base64,${LOCKED_PDF}` },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const page = within(document.body);

    // Cancelling leaves a way back to the question.
    await userEvent.click(
      await page.findByRole("button", { name: "Cancel" }, SLOW),
    );
    await userEvent.click(
      await canvas.findByRole("button", { name: "Unlock" }),
    );

    const password = await page.findByLabelText("Password");
    await userEvent.type(password, "open says me{Enter}");
    await page.findByText("Wrong password. Try again.");
    await userEvent.clear(password);
    await userEvent.type(password, "open sesame{Enter}");
    await canvas.findByText("/ 1", {}, SLOW);
    await waitFor(() =>
      expect(page.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    await expect(
      canvas.queryByRole("button", { name: "Unlock" }),
    ).not.toBeInTheDocument();
  },
};
