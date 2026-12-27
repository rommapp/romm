import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import StreamingSection from "./StreamingSection.vue";

const { adminListContainers, releaseSession, confirm, push } = vi.hoisted(
  () => ({
    adminListContainers: vi.fn(),
    releaseSession: vi.fn(),
    confirm: vi.fn(),
    push: vi.fn(),
  }),
);

vi.mock("@/app/islands/streaming/api", () => ({
  default: { adminListContainers, releaseSession },
}));

vi.mock("vue-i18n");

vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/app/plugins/router", () => ({
  ROUTES: { STREAM_DESKTOP: "stream-desktop" },
}));

vi.mock("@/app/composables/useConfirm", () => ({ useConfirm: () => confirm }));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: vi.fn(), error: vi.fn() }),
}));

const RButtonStub = {
  name: "RButton",
  props: ["disabled", "prependIcon"],
  template: "<button :disabled='disabled'><slot /></button>",
};

function container(overrides: Record<string, unknown> = {}) {
  return {
    container: "http://webstation:8000",
    name: "WEBSTATION-DEV",
    label: "Webstation",
    host: "https://webstation:8080",
    platforms: ["ps2"],
    supports_desktop: true,
    configured: true,
    draining: false,
    session: null,
    ...overrides,
  };
}

async function mountSection() {
  const wrapper = mount(StreamingSection, {
    global: {
      stubs: {
        RButton: RButtonStub,
        RIcon: true,
        RSpinner: true,
      },
    },
  });
  await flushPromises();
  return wrapper;
}

function desktopButton(wrapper: Awaited<ReturnType<typeof mountSection>>) {
  return wrapper
    .findAllComponents(RButtonStub)
    .find((btn) => btn.props("prependIcon") === "mdi-desktop-classic");
}

describe("StreamingSection draining containers", () => {
  beforeEach(() => {
    confirm.mockReset();
    push.mockReset();
    releaseSession.mockReset();
    adminListContainers.mockReset();
    adminListContainers.mockResolvedValue({
      data: { enabled: true, containers: [container()] },
    });
  });

  it("calls a free container idle", async () => {
    const wrapper = await mountSection();

    expect(wrapper.find(".r-streaming__state").text()).toBe(
      "settings.streaming-idle",
    );
    expect(desktopButton(wrapper)?.props("disabled")).toBe(false);
  });

  it("says a draining container is still shutting down its last session", async () => {
    adminListContainers.mockResolvedValue({
      data: { enabled: true, containers: [container({ draining: true })] },
    });

    const wrapper = await mountSection();

    expect(wrapper.find(".r-streaming__state").text()).toBe(
      "settings.streaming-draining",
    );
  });

  it("holds the desktop shut until the drain finishes", async () => {
    adminListContainers.mockResolvedValue({
      data: { enabled: true, containers: [container({ draining: true })] },
    });

    const wrapper = await mountSection();

    expect(desktopButton(wrapper)?.props("disabled")).toBe(true);
  });
});

describe("StreamingSection desktop link", () => {
  beforeEach(() => {
    push.mockReset();
    adminListContainers.mockReset();
    adminListContainers.mockResolvedValue({
      data: { enabled: true, containers: [container()] },
    });
  });

  it("names the container by its name, not its broker host", async () => {
    const wrapper = await mountSection();

    await desktopButton(wrapper)?.trigger("click");

    expect(push).toHaveBeenCalledWith({
      name: "stream-desktop",
      query: { container: "WEBSTATION-DEV" },
    });
  });
});
