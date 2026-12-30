import type {
  SetupLibraryResponse,
  SetupPlatformsResponse,
} from "@/__generated__";
import api from "@/app/services/api";

/** @deprecated Import `SetupLibraryResponse` from `@/__generated__`. */
export type SetupLibraryInfo = SetupLibraryResponse;

export default {
  async getLibraryInfo() {
    return await api.get<SetupLibraryResponse>("/setup/library");
  },

  async createPlatforms(platformSlugs: string[], skipEmptyPlatforms?: boolean) {
    return await api.post<SetupPlatformsResponse>(
      "/setup/platforms",
      platformSlugs,
      { params: { skip_empty_platforms: skipEmptyPlatforms } },
    );
  },
};
