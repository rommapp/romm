/* eslint-disable vue/one-component-per-file */
import { flushPromises, shallowMount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, ref } from "vue";
import type { UserIdentitySchema } from "@/__generated__";
import { platformFixture } from "@/utils/platform.fixtures";
import IdentityTab from "./IdentityTab.vue";

const {
  getUserIdentities,
  uploadUserIdentity,
  deleteUserIdentity,
  confirm,
  success,
  error,
  permissions,
} = vi.hoisted(() => ({
  getUserIdentities: vi.fn(),
  uploadUserIdentity: vi.fn(),
  deleteUserIdentity: vi.fn(),
  confirm: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  permissions: { canWrite: true },
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock("@/services/api/user-identity", () => ({
  default: { getUserIdentities, uploadUserIdentity, deleteUserIdentity },
}));

vi.mock("@/composables/useCan", () => ({
  useCan: () => ref(permissions.canWrite),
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
  props: { disabled: { type: Boolean, default: false } },
  emits: ["click"],
  template:
    "<button :disabled='disabled' @click=\"$emit('click')\"><slot /></button>",
});
const EmptyStateStub = defineComponent({
  name: "REmptyState",
  props: {
    title: { type: String, default: "" },
    hint: { type: String, default: "" },
  },
  template:
    "<div><span>{{ title }}</span><span>{{ hint }}</span><slot name='actions' /></div>",
});
const PassthroughStub = defineComponent({
  template: "<span><slot /></span>",
});
const HashChipStub = defineComponent({
  name: "HashChip",
  props: { value: { type: String, default: "" } },
  template: "<span>{{ value }}</span>",
});

function identity(
  overrides: Partial<UserIdentitySchema> = {},
): UserIdentitySchema {
  return {
    id: 7,
    user_id: 2,
    platform_id: 1,
    name: "Xbox",
    format_version: 1,
    file_name: "identity.bin",
    file_name_no_tags: "identity",
    file_name_no_ext: "identity",
    file_extension: "bin",
    file_path: "users/user/identities/xbox",
    file_size_bytes: 128,
    full_path: "users/user/identities/xbox/identity.bin",
    content_hash: "0123456789abcdef0123456789abcdef",
    missing_from_fs: false,
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
    ...overrides,
  };
}

function mountTab() {
  return shallowMount(IdentityTab, {
    props: { platform: platformFixture({ id: 1, slug: "xbox", name: "Xbox" }) },
    global: {
      stubs: {
        RDropzone: DropzoneStub,
        RButton: ButtonStub,
        REmptyState: EmptyStateStub,
        RChip: PassthroughStub,
        RIcon: true,
        RSkeletonBlock: true,
        HashChip: HashChipStub,
      },
    },
  });
}

function button(wrapper: ReturnType<typeof mountTab>, label: string) {
  return wrapper
    .findAllComponents({ name: "RButton" })
    .find(
      (candidate) => candidate.text() === label && !candidate.props("disabled"),
    );
}

describe("IdentityTab", () => {
  beforeEach(() => {
    permissions.canWrite = true;
    getUserIdentities.mockResolvedValue({ data: [] });
    uploadUserIdentity.mockResolvedValue(identity());
    deleteUserIdentity.mockResolvedValue({});
    confirm.mockResolvedValue(true);
  });

  it("loads the current user's identity for the platform", async () => {
    getUserIdentities.mockResolvedValue({ data: [identity()] });
    const wrapper = mountTab();
    await flushPromises();

    expect(getUserIdentities).toHaveBeenCalledWith({ platformId: 1 });
    expect(wrapper.text()).toContain("identity.bin");
    expect(wrapper.text()).toContain(identity().content_hash);
  });

  it("uploads a selected identity file", async () => {
    const wrapper = mountTab();
    await flushPromises();
    const file = new File(["identity"], "identity.bin");

    wrapper.findComponent({ name: "RDropzone" }).vm.$emit("files", [file]);
    await flushPromises();
    await button(wrapper, "platform.identity-upload")?.vm.$emit("click");
    await flushPromises();

    expect(uploadUserIdentity).toHaveBeenCalledWith({ platformId: 1, file });
    expect(wrapper.text()).toContain("identity.bin");
    expect(success).toHaveBeenCalledWith("platform.identity-upload-success", {
      icon: "mdi-check-circle",
    });
  });

  it("does not replace an identity when confirmation is rejected", async () => {
    getUserIdentities.mockResolvedValue({ data: [identity()] });
    confirm.mockResolvedValue(false);
    const wrapper = mountTab();
    await flushPromises();
    const file = new File(["new"], "replacement.bin");

    wrapper.findComponent({ name: "RDropzone" }).vm.$emit("files", [file]);
    await flushPromises();
    await button(wrapper, "platform.identity-replace")?.vm.$emit("click");
    await flushPromises();

    expect(uploadUserIdentity).not.toHaveBeenCalled();
  });

  it("replaces through the upsert endpoint after confirmation", async () => {
    getUserIdentities.mockResolvedValue({ data: [identity()] });
    uploadUserIdentity.mockResolvedValue(
      identity({ file_name: "replacement.bin" }),
    );
    const wrapper = mountTab();
    await flushPromises();
    const file = new File(["new"], "replacement.bin");

    wrapper.findComponent({ name: "RDropzone" }).vm.$emit("files", [file]);
    await flushPromises();
    await button(wrapper, "platform.identity-replace")?.vm.$emit("click");
    await flushPromises();

    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        title: "platform.identity-replace",
        tone: "warning",
      }),
    );
    expect(uploadUserIdentity).toHaveBeenCalledWith({ platformId: 1, file });
    expect(wrapper.text()).toContain("replacement.bin");
  });

  it("deletes with typed filesystem confirmation", async () => {
    getUserIdentities.mockResolvedValue({ data: [identity()] });
    const wrapper = mountTab();
    await flushPromises();

    await button(wrapper, "common.delete")?.vm.$emit("click");
    await flushPromises();

    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({
        title: "platform.identity-delete-title",
        tone: "danger",
        requireTyped: "rom.delete-keyword",
      }),
    );
    expect(deleteUserIdentity).toHaveBeenCalledWith(7);
    expect(wrapper.findComponent({ name: "RDropzone" }).exists()).toBe(true);
    expect(wrapper.text()).not.toContain("identity.bin");
  });

  it("keeps download available without write permission", async () => {
    permissions.canWrite = false;
    getUserIdentities.mockResolvedValue({ data: [identity()] });
    const wrapper = mountTab();
    await flushPromises();

    expect(button(wrapper, "common.download")).toBeDefined();
    expect(button(wrapper, "common.delete")).toBeUndefined();
    expect(button(wrapper, "platform.identity-replace")).toBeUndefined();
  });

  it("shows a retryable load error", async () => {
    getUserIdentities.mockRejectedValueOnce(new Error("offline"));
    const wrapper = mountTab();
    await flushPromises();

    expect(wrapper.text()).toContain("platform.identity-load-failed");
    getUserIdentities.mockResolvedValueOnce({ data: [identity()] });
    await button(wrapper, "platform.identity-retry")?.vm.$emit("click");
    await flushPromises();
    expect(wrapper.text()).toContain("identity.bin");
  });
});
