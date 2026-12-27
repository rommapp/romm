import { flushPromises, mount } from "@vue/test-utils";
import mitt from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ClientTokenSchema } from "@/__generated__";
import type { Events } from "@/app/types/emitter";
import CreateClientTokenDialog from "./CreateClientTokenDialog.vue";

const { regenerateToken, updateToken, pairToken, pollPairStatus, success } =
  vi.hoisted(() => ({
    updateToken: vi.fn(),
    regenerateToken: vi.fn(),
    pairToken: vi.fn(),
    pollPairStatus: vi.fn(),
    success: vi.fn(),
  }));

// Each encode waits for releaseQR() so a test can look between the code
// changing and the new image arriving.
const { toDataURL, releaseQR } = vi.hoisted(() => {
  let pending: Array<() => void> = [];
  return {
    toDataURL: vi.fn(
      (text: string) =>
        new Promise<string>((resolve) =>
          pending.push(() => resolve(`qr:${text}`)),
        ),
    ),
    releaseQR: () => {
      pending.forEach((resolve) => resolve());
      pending = [];
    },
  };
});

vi.mock("vue-i18n");

vi.mock("qrcode", () => ({ default: { toDataURL } }));

vi.mock("@/app/_client-api-tokens/api/client-token", () => ({
  CLIENT_TOKEN_NAME_MAX_LENGTH: 255,
  DEVICE_EXCLUDED_SCOPES: ["users.read", "users.write"],
  default: { regenerateToken, updateToken, pairToken, pollPairStatus },
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success, error: vi.fn() }),
}));

vi.mock("@/app/composables/useClipboard", () => ({
  useClipboard: () => ({ copy: vi.fn() }),
}));

const token: ClientTokenSchema = {
  id: 5,
  name: "Deck",
  scopes: [],
  enabled: true,
  expires_at: null,
  last_used_at: null,
  created_at: "2026-01-01T00:00:00Z",
  user_id: 1,
};

function mountDialog() {
  const emitter = mitt<Events>();
  const wrapper = mount(CreateClientTokenDialog, {
    global: {
      provide: { emitter },
      stubs: {
        RDialog: {
          props: { modelValue: { type: Boolean, default: false } },
          template:
            '<div v-if="modelValue"><slot name="content" /><slot name="footer" /></div>',
        },
        RButton: {
          emits: ["click"],
          template: "<button @click=\"$emit('click')\"><slot /></button>",
        },
        RCheckbox: {
          props: {
            label: { type: String, default: "" },
            modelValue: { type: Boolean, default: false },
          },
          emits: ["update:modelValue"],
          template:
            '<button class="scope" @click="$emit(\'update:modelValue\', !modelValue)">{{ label }}</button>',
        },
        RIcon: true,
        RProgressCircular: true,
        RSelect: true,
        RTextField: true,
      },
    },
  });
  return { wrapper, emitter };
}

async function openPairing(expiresIn: number) {
  pairToken.mockResolvedValue({
    data: { code: "ABC123", expires_in: expiresIn },
  });
  const { wrapper, emitter } = mountDialog();
  emitter.emit("showRegenerateClientTokenDialog", token);
  await flushPromises();
  const pair = wrapper
    .findAll("button")
    .find((b) => b.text() === "settings.pair-device");
  await pair!.trigger("click");
  await flushPromises();
  return { wrapper, emitter };
}

function qrSrc(wrapper: Awaited<ReturnType<typeof openPairing>>["wrapper"]) {
  const img = wrapper.find(".r-tok-dialog__qr-code");
  return img.exists() ? img.attributes("src") : undefined;
}

function counter(wrapper: Awaited<ReturnType<typeof openPairing>>["wrapper"]) {
  return wrapper.find(".r-tok-dialog__pair-counter");
}

describe("CreateClientTokenDialog pairing", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    regenerateToken.mockResolvedValue({ data: { id: 5, raw_token: "rmm_x" } });
    pollPairStatus.mockResolvedValue({ data: {} });
  });

  it("counts down, polling every third second, then expires", async () => {
    const { wrapper } = await openPairing(6);
    expect(counter(wrapper).text()).toBe("6s");

    await vi.advanceTimersByTimeAsync(1000);
    expect(counter(wrapper).text()).toBe("5s");
    expect(pollPairStatus).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(2000);
    expect(pollPairStatus).toHaveBeenCalledExactlyOnceWith("ABC123");

    await vi.advanceTimersByTimeAsync(3000);
    expect(pollPairStatus).toHaveBeenCalledOnce();
    expect(counter(wrapper).exists()).toBe(false);
    expect(wrapper.text()).toContain("settings.client-token-pair-expired");
  });

  // The poll answers 4xx once the device has claimed the code.
  it("reports the claim and stops when the poll is refused", async () => {
    pollPairStatus.mockRejectedValue(new Error("gone"));
    const { wrapper } = await openPairing(9);

    await vi.advanceTimersByTimeAsync(3000);
    expect(success).toHaveBeenCalledWith(
      "settings.client-token-pair-claimed",
      expect.anything(),
    );

    await vi.advanceTimersByTimeAsync(6000);
    expect(pollPairStatus).toHaveBeenCalledOnce();
    expect(wrapper.text()).not.toContain("settings.client-token-pair-expired");
  });

  it("stops polling once the dialog closes", async () => {
    const { wrapper } = await openPairing(9);

    const close = wrapper
      .findAll("button")
      .find((b) => b.text() === "common.close");
    await close!.trigger("click");
    await vi.advanceTimersByTimeAsync(9000);

    expect(pollPairStatus).not.toHaveBeenCalled();
  });

  it("encodes the pair URL and never shows an expired code's QR", async () => {
    const { wrapper } = await openPairing(3);
    releaseQR();
    await flushPromises();
    expect(qrSrc(wrapper)).toBe(
      `qr:${window.location.origin}/pair?code=ABC1-23`,
    );

    await vi.advanceTimersByTimeAsync(3000);
    pairToken.mockResolvedValue({ data: { code: "XYZ789", expires_in: 9 } });
    const regenerate = wrapper
      .findAll("button")
      .find((b) => b.text() === "settings.regenerate-code");
    await regenerate!.trigger("click");
    await flushPromises();
    expect(qrSrc(wrapper)).toBeUndefined();

    releaseQR();
    await flushPromises();
    expect(qrSrc(wrapper)).toBe(
      `qr:${window.location.origin}/pair?code=XYZ7-89`,
    );
  });
});

describe("CreateClientTokenDialog editing", () => {
  it("saves changed scopes, offering a scope the owner has lost", async () => {
    updateToken.mockResolvedValue({ data: token });
    const { wrapper, emitter } = mountDialog();
    emitter.emit("showEditClientTokenDialog", {
      ...token,
      scopes: ["me.read", "users.write"],
    });
    await flushPromises();

    const lost = wrapper
      .findAll("button.scope")
      .find((b) => b.text() === "users.write");
    await lost!.trigger("click");
    const save = wrapper
      .findAll("button")
      .find((b) => b.text() === "common.save");
    await save!.trigger("click");
    await flushPromises();

    expect(updateToken).toHaveBeenCalledExactlyOnceWith(5, {
      scopes: ["me.read"],
    });
    expect(wrapper.emitted("saved")).toHaveLength(1);
    expect(wrapper.text()).toBe("");
  });

  it("leaves the scopes out of a rename", async () => {
    updateToken.mockResolvedValue({ data: token });
    const { wrapper, emitter } = mountDialog();
    emitter.emit("showEditClientTokenDialog", {
      ...token,
      name: " Deck ",
      scopes: ["me.read"],
    });
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((b) => b.text() === "common.save")!
      .trigger("click");
    await flushPromises();

    expect(updateToken).toHaveBeenCalledExactlyOnceWith(5, { name: "Deck" });
  });

  it("stays open for another token when an earlier save finishes", async () => {
    let finish!: () => void;
    updateToken.mockReturnValue(
      new Promise<void>((resolve) => (finish = resolve)),
    );
    const { wrapper, emitter } = mountDialog();
    emitter.emit("showEditClientTokenDialog", {
      ...token,
      scopes: ["me.read"],
    });
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((b) => b.text() === "common.save")!
      .trigger("click");

    emitter.emit("showEditClientTokenDialog", {
      ...token,
      id: 6,
      scopes: ["roms.read"],
    });
    finish();
    await flushPromises();

    expect(wrapper.text()).toContain("roms.read");
  });
});
