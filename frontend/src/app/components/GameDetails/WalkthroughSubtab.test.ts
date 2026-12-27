import { flushPromises, mount } from "@vue/test-utils";
import { AxiosHeaders, type AxiosResponse } from "axios";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import type { AddedWalkthroughSchema } from "@/__generated__";
import romApi from "@/app/services/api/rom";
import { detailedRomFixture } from "@/app/utils/rom.fixtures";
import WalkthroughSubtab from "./WalkthroughSubtab.vue";

// The archive date is shown in local time.
process.env.TZ = "UTC";

const { success } = vi.hoisted(() => ({ success: vi.fn() }));

vi.mock("vue-i18n");
vi.mock("@/app/composables/useCan", () => ({ useCan: () => ref(true) }));
vi.mock("@/app/composables/useConfirm", () => ({
  useConfirm: () => vi.fn().mockResolvedValue(true),
}));
vi.mock("@/app/composables/useRomFileUpload", () => ({
  ROM_UPLOAD_FOLDERS: { walkthrough: "walkthrough" },
  useRomFileUpload: () => ({ uploadFiles: vi.fn() }),
}));
vi.mock("@/app/composables/useRomSync", () => ({
  useRomSync: () => ({ refetchRom: vi.fn() }),
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success, error: vi.fn() }),
}));
vi.mock("@/app/services/api/rom", () => ({
  default: { addGamefaqsWalkthrough: vi.fn() },
}));

function addedWalkthroughResponse(
  archivedAt: string | null,
): AxiosResponse<AddedWalkthroughSchema> {
  return {
    data: { archived_at: archivedAt },
    status: 201,
    statusText: "Created",
    headers: {},
    config: { headers: new AxiosHeaders() },
  };
}

async function addFromUrl(archivedAt: string | null) {
  vi.mocked(romApi.addGamefaqsWalkthrough).mockResolvedValue(
    addedWalkthroughResponse(archivedAt),
  );
  const wrapper = mount(WalkthroughSubtab, {
    props: { rom: detailedRomFixture() },
    global: { stubs: { RDropzone: true } },
  });
  const field = wrapper.get("input");
  await field.setValue("https://gamefaqs.gamespot.com/snes/1-game/faqs/1");
  await field.trigger("keyup.enter");
  await flushPromises();
}

describe("WalkthroughSubtab add from URL", () => {
  beforeEach(() => success.mockClear());

  it("names the date of an archived copy", async () => {
    await addFromUrl("2026-04-05T14:24:35+00:00");
    expect(success).toHaveBeenCalledWith(
      'rom.walkthrough-added-archived:{"date":"Apr 5, 2026"}',
      expect.anything(),
    );
  });

  it("shows the plain message for a guide from GameFAQs", async () => {
    await addFromUrl(null);
    expect(success).toHaveBeenCalledWith(
      "rom.walkthrough-added",
      expect.anything(),
    );
  });
});
