import { flushPromises, mount } from "@vue/test-utils";
import mitt from "mitt";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ClientTokenSchema } from "@/app/_client-api-tokens/api/client-token";
import type { Events } from "@/app/types/emitter";
import { RSwitch } from "@/lib";
import ClientApiTokens from "./ClientApiTokens.vue";

const { fetchTokens, updateToken, error } = vi.hoisted(() => ({
  fetchTokens: vi.fn(),
  updateToken: vi.fn(),
  error: vi.fn(),
}));

vi.mock("vue-i18n");

vi.mock("@/app/_client-api-tokens/api/client-token", () => ({
  default: { fetchTokens, updateToken },
}));

vi.mock("@/app/services/api/device", () => ({
  default: { fetchDevices: () => Promise.resolve({ data: [] }) },
}));

vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success: vi.fn(), error }),
}));

const token: ClientTokenSchema = {
  id: 5,
  name: "Deck",
  scopes: ["me.read"],
  enabled: true,
  expires_at: null,
  last_used_at: null,
  created_at: "2026-01-01T00:00:00Z",
  user_id: 1,
};

async function mountView() {
  const wrapper = mount(ClientApiTokens, {
    global: {
      provide: { emitter: mitt<Events>() },
      stubs: { CreateClientTokenDialog: true, DocsLink: true, ScopeCell: true },
    },
  });
  await flushPromises();
  return wrapper;
}

describe("ClientApiTokens enabled switch", () => {
  beforeEach(() => {
    fetchTokens.mockResolvedValue({ data: [{ ...token }] });
  });

  it("disables the token and shows it off", async () => {
    updateToken.mockResolvedValue({ data: { ...token, enabled: false } });
    const wrapper = await mountView();

    await wrapper.findComponent(RSwitch).trigger("click");
    await flushPromises();

    expect(updateToken).toHaveBeenCalledExactlyOnceWith(5, { enabled: false });
    expect(wrapper.findComponent(RSwitch).props("modelValue")).toBe(false);
  });

  it("ignores a second toggle while the first is saving", async () => {
    let finish!: () => void;
    updateToken.mockReturnValue(
      new Promise<void>((resolve) => (finish = resolve)),
    );
    const wrapper = await mountView();

    await wrapper.findComponent(RSwitch).trigger("click");
    await wrapper.findComponent(RSwitch).trigger("click");

    expect(updateToken).toHaveBeenCalledOnce();
    expect(wrapper.findComponent(RSwitch).props("modelValue")).toBe(false);

    finish();
    await flushPromises();
    await wrapper.findComponent(RSwitch).trigger("click");
    expect(updateToken).toHaveBeenLastCalledWith(5, { enabled: true });
  });

  it("switches back when the update fails", async () => {
    updateToken.mockRejectedValue(new Error("offline"));
    const wrapper = await mountView();

    await wrapper.findComponent(RSwitch).trigger("click");
    await flushPromises();

    expect(error).toHaveBeenCalledOnce();
    expect(wrapper.findComponent(RSwitch).props("modelValue")).toBe(true);
  });
});
