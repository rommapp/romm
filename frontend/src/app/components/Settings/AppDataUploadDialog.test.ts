import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import storePlatforms from "@/app/stores/platforms";
import { platformFixture } from "@/app/utils/platform.fixtures";
import AppDataUploadDialog from "./AppDataUploadDialog.vue";

const { putAppData, snackbarError } = vi.hoisted(() => ({
  putAppData: vi.fn(),
  snackbarError: vi.fn(),
}));

vi.mock("vue-i18n");
vi.mock("@/app/services/api/appdata", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/app/services/api/appdata")>()),
  default: { putAppData },
}));
vi.mock("@/app/composables/useSnackbar", () => ({
  useSnackbar: () => ({ error: snackbarError }),
}));

const RDialog = {
  template: `<div><slot name="header" /><slot name="content" /><slot name="footer" /></div>`,
};

const RTextField = {
  props: { modelValue: { type: String, default: "" }, label: String },
  emits: ["update:modelValue"],
  template: `<input :data-label="label" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
};

const RSelect = {
  props: { modelValue: { type: String, default: null }, items: Array },
  emits: ["update:modelValue"],
  template: `
    <select :value="modelValue" @change="$emit('update:modelValue', $event.target.value)">
      <option v-for="item in items" :key="item.value" :value="item.value">{{ item.title }}</option>
    </select>`,
};

const RDropzone = {
  emits: ["files"],
  template: `<div class="dropzone" />`,
};

const RButton = {
  props: { disabled: Boolean },
  emits: ["click"],
  template: `<button type="button" :disabled="disabled" @click="$emit('click')"><slot /></button>`,
};

function mountDialog(
  identity = false,
  maxValueBytes = 1024,
  existingKeys: string[] = [],
) {
  return mount(AppDataUploadDialog, {
    props: { modelValue: false, identity, maxValueBytes, existingKeys },
    global: { stubs: { RDialog, RTextField, RSelect, RDropzone, RButton } },
  });
}

async function open(wrapper: ReturnType<typeof mountDialog>) {
  await wrapper.setProps({ modelValue: true });
  await flushPromises();
}

function pick(wrapper: ReturnType<typeof mountDialog>, file: File) {
  wrapper.findComponent(RDropzone).vm.$emit("files", [file]);
}

const submit = (wrapper: ReturnType<typeof mountDialog>) =>
  wrapper.get("button");

beforeEach(() => {
  const platforms = storePlatforms();
  platforms.fetchPlatforms = vi.fn().mockResolvedValue([]);
  platforms.allPlatforms = [
    platformFixture({ id: 1, slug: "3ds", display_name: "Nintendo 3DS" }),
    platformFixture({ id: 2, slug: "Custom Thing", display_name: "Custom" }),
  ];
});

describe("AppDataUploadDialog", () => {
  it("uploads to the namespace and key the user typed", async () => {
    putAppData.mockResolvedValue({});
    const wrapper = mountDialog();
    await open(wrapper);

    await wrapper
      .get('[data-label="settings.appdata-namespace"]')
      .setValue("kyodai");
    await wrapper
      .get('[data-label="settings.appdata-key"]')
      .setValue("settings.json");
    const file = new File(["{}"], "settings.json");
    pick(wrapper, file);
    await flushPromises();
    await submit(wrapper).trigger("click");
    await flushPromises();

    expect(putAppData).toHaveBeenCalledWith("kyodai", "settings.json", file);
    expect(wrapper.emitted("saved")).toHaveLength(1);
    expect(wrapper.emitted("update:modelValue")?.at(-1)).toEqual([false]);
  });

  it("keeps upload disabled for a name the server would reject", async () => {
    const wrapper = mountDialog();
    await open(wrapper);

    await wrapper
      .get('[data-label="settings.appdata-namespace"]')
      .setValue("Kyodai");
    await wrapper.get('[data-label="settings.appdata-key"]').setValue("x");
    pick(wrapper, new File(["{}"], "x"));
    await flushPromises();

    expect(submit(wrapper).attributes("disabled")).toBeDefined();
  });

  it("stores an identity under the platform slug", async () => {
    putAppData.mockResolvedValue({});
    const wrapper = mountDialog(true);
    await open(wrapper);

    const options = wrapper.findAll("option").map((o) => o.text());
    expect(options).toEqual(["Nintendo 3DS"]);
    await wrapper.get("select").setValue("3ds");
    const file = new File(["SEED"], "movable.sed");
    pick(wrapper, file);
    await flushPromises();
    await submit(wrapper).trigger("click");
    await flushPromises();

    expect(putAppData).toHaveBeenCalledWith("identity", "3ds", file);
  });

  it("labels the button Replace when the target is already stored", async () => {
    const wrapper = mountDialog(true, 1024, ["identity/3ds"]);
    await open(wrapper);

    expect(submit(wrapper).text()).toBe("common.upload");
    await wrapper.get("select").setValue("3ds");

    expect(submit(wrapper).text()).toBe("settings.appdata-replace");
  });

  it("refuses a file over the value limit", async () => {
    const wrapper = mountDialog(true, 2);
    await open(wrapper);

    await wrapper.get("select").setValue("3ds");
    pick(wrapper, new File(["TOO BIG"], "movable.sed"));
    await flushPromises();

    expect(wrapper.text()).toContain("settings.appdata-file-too-large");
    expect(submit(wrapper).attributes("disabled")).toBeDefined();
  });

  it("reports a failed upload and stays open", async () => {
    putAppData.mockRejectedValue(new Error("boom"));
    const wrapper = mountDialog(true);
    await open(wrapper);

    await wrapper.get("select").setValue("3ds");
    pick(wrapper, new File(["SEED"], "movable.sed"));
    await flushPromises();
    await submit(wrapper).trigger("click");
    await flushPromises();

    expect(snackbarError).toHaveBeenCalled();
    expect(wrapper.emitted("saved")).toBeUndefined();
  });
});
