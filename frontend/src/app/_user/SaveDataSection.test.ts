import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import storeAuth from "@/app/stores/auth";
import { userFixture } from "@/app/utils/user.fixtures";
import SaveDataSection from "./SaveDataSection.vue";

vi.mock("vue-i18n");

function mountSection(scopes: string[]) {
  storeAuth().setCurrentUser(userFixture({ oauth_scopes: scopes }));
  return mount(SaveDataSection);
}

describe("SaveDataSection", () => {
  it("links to the export as a download", () => {
    const link = mountSection(["assets.read"]).get("a");
    expect(link.attributes("href")).toBe("/api/export/save-data");
    expect(link.attributes()).toHaveProperty("download");
  });

  it("is hidden from a user who can't read assets", () => {
    expect(mountSection([]).find("a").exists()).toBe(false);
  });
});
