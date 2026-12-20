/* eslint-disable vue/one-component-per-file */
import { flushPromises, shallowMount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";
import type { UserIdentitySchema } from "@/__generated__";
import { platformFixture } from "@/utils/platform.fixtures";
import IdentityTab from "./IdentityTab.vue";

const { getIdentity, uploadIdentity, deleteIdentity, confirm, success, error } =
  vi.hoisted(() => ({
    getIdentity: vi.fn(),
    uploadIdentity: vi.fn(),
    deleteIdentity: vi.fn(),
    confirm: vi.fn(),
    success: vi.fn(),
    error: vi.fn(),
  }));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock("@/services/api/platform-identity", () => ({
  default: {
    getIdentity,
    uploadIdentity,
    deleteIdentity,
    contentUrl: (id: number) => `/api/platforms/${id}/identity/content`,
  },
}));

vi.mock("@/composables/useConfirm", () => ({
  useConfirm: () => confirm,
}));

vi.mock("@/composables/useSnackbar", () => ({
  useSnackbar: () => ({ success, error }),
}));

const DropzoneStub = defineComponent({
  name: "RDropzone",
  emits: ["files"],
  setup(_props, { expose }) {
    expose({ open: vi.fn() });
  },
  template: "<div><slot /></div>",
});
const ButtonStub = defineComponent({
  name: "RButton",
  emits: ["click"],
  template: "<button @click=\"$emit('click')\"><slot /></button>",
});
const EmptyStateStub = defineComponent({
  name: "REmptyState",
  props: { title: { type: String, default: "" } },
  template: "<div><span>{{ title }}</span><slot name='actions' /></div>",
});
const PassthroughStub = defineComponent({
  template: "<span><slot /></span>",
});

function identity(
  overrides: Partial<UserIdentitySchema> = {},
): UserIdentitySchema {
  return {
    platform_id: 1,
    file_name: "movable.sed",
    file_size_bytes: 320,
    content_hash: "0123456789abcdef0123456789abcdef",
    created_at: "2026-12-20T00:00:00Z",
    updated_at: "2026-12-20T00:00:00Z",
    ...overrides,
  };
}

function mountTab() {
  return shallowMount(IdentityTab, {
    props: { platform: platformFixture({ id: 1, slug: "3ds", name: "3DS" }) },
    global: {
      stubs: {
        RDropzone: DropzoneStub,
        RButton: ButtonStub,
        REmptyState: EmptyStateStub,
        RChip: PassthroughStub,
        RIcon: true,
        RSkeletonBlock: true,
        HashChip: true,
      },
    },
  });
}

function button(wrapper: ReturnType<typeof mountTab>, label: string) {
  const found = wrapper.findAll("button").find((b) => b.text() === label);
  if (!found) throw new Error(`no ${label} button`);
  return found;
}

describe("IdentityTab", () => {
  beforeEach(() => {
    confirm.mockResolvedValue(true);
  });

  it("uploads a dropped file when the platform has no identity", async () => {
    getIdentity.mockResolvedValue(null);
    uploadIdentity.mockResolvedValue(identity());
    const wrapper = mountTab();
    await flushPromises();

    const file = new File(["key"], "movable.sed");
    wrapper.findComponent(DropzoneStub).vm.$emit("files", [file]);
    await flushPromises();

    expect(confirm).not.toHaveBeenCalled();
    expect(uploadIdentity).toHaveBeenCalledWith(1, file);
    expect(wrapper.text()).toContain("movable.sed");
    expect(success).toHaveBeenCalled();
  });

  it("asks before replacing, and keeps the identity when declined", async () => {
    getIdentity.mockResolvedValue(identity());
    confirm.mockResolvedValue(false);
    const wrapper = mountTab();
    await flushPromises();

    wrapper
      .findComponent(DropzoneStub)
      .vm.$emit("files", [new File(["new"], "otp.bin")]);
    await flushPromises();

    expect(confirm).toHaveBeenCalledOnce();
    expect(uploadIdentity).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("movable.sed");
  });

  it("deletes after confirmation", async () => {
    getIdentity.mockResolvedValue(identity());
    deleteIdentity.mockResolvedValue(undefined);
    const wrapper = mountTab();
    await flushPromises();

    await button(wrapper, "common.delete").trigger("click");
    await flushPromises();

    expect(deleteIdentity).toHaveBeenCalledWith(1);
    expect(wrapper.text()).not.toContain("movable.sed");
  });

  it("shows a retry when loading fails", async () => {
    getIdentity.mockRejectedValueOnce(new Error("boom"));
    const wrapper = mountTab();
    await flushPromises();
    expect(wrapper.text()).toContain("platform.identity-load-failed");

    getIdentity.mockResolvedValue(identity());
    await button(wrapper, "platform.identity-retry").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("movable.sed");
  });

  it("reports a failed upload without dropping the current identity", async () => {
    getIdentity.mockResolvedValue(identity());
    uploadIdentity.mockRejectedValue(new Error("nope"));
    const wrapper = mountTab();
    await flushPromises();

    wrapper
      .findComponent(DropzoneStub)
      .vm.$emit("files", [new File(["new"], "otp.bin")]);
    await flushPromises();

    expect(error).toHaveBeenCalled();
    expect(wrapper.text()).toContain("movable.sed");
  });
});
