import { defineStore } from "pinia";
import type { PlatformSchema } from "@/__generated__";
import platformApi from "@/services/api/platform";
import { toError } from "@/utils/toError";
import { uniqueBy } from "@/utils/uniqueBy";

export type Platform = PlatformSchema;

export default defineStore("platforms", {
  state: () => ({
    allPlatforms: [] as Platform[],
    filesystemPlatforms: [] as Platform[],
    filterText: "" as string,
    fetchingPlatforms: false as boolean,
    platformsRequest: null as Promise<Platform[]> | null,
  }),

  getters: {
    totalGames: ({ allPlatforms: value }) =>
      value.reduce((count, p) => count + p.rom_count, 0),
    filledPlatforms: ({ allPlatforms: all }) =>
      all
        .filter((p) => p.rom_count > 0)
        .sort((a, b) => a.display_name.localeCompare(b.display_name)),
    filteredPlatforms: ({ allPlatforms: all, filterText }) =>
      all
        .filter(
          (p) =>
            p.rom_count > 0 &&
            p.display_name.toLowerCase().includes(filterText.toLowerCase()),
        )
        .sort((a, b) => a.display_name.localeCompare(b.display_name)),
    // Existing database platforms + unscanned folders on disk
    scannablePlatforms: ({ allPlatforms: all, filesystemPlatforms: fs }) =>
      uniqueBy([...all, ...fs], (p) => p.fs_slug).sort((a, b) =>
        a.display_name.localeCompare(b.display_name),
      ),
  },

  actions: {
    _reorder() {
      this.allPlatforms = uniqueBy(this.allPlatforms, (p) => p.id).sort(
        (a, b) => {
          return a.display_name.localeCompare(b.display_name);
        },
      );
    },
    /** Load the platform list, joining a load already running. `force` waits
     * for that load to settle and starts a new one. */
    fetchPlatforms({ force = false } = {}): Promise<Platform[]> {
      if (this.platformsRequest) {
        if (!force) return this.platformsRequest;
        return this.platformsRequest
          .catch(() => {})
          .then(() => this.fetchPlatforms());
      }
      this.fetchingPlatforms = true;

      this.platformsRequest = platformApi
        .getPlatforms()
        .then(({ data: platforms }) => {
          this.allPlatforms = platforms;
          return platforms;
        })
        .catch((error) => {
          console.error(error);
          throw toError(error);
        })
        .finally(() => {
          this.fetchingPlatforms = false;
          this.platformsRequest = null;
        });
      return this.platformsRequest;
    },
    fetchFilesystemPlatforms(): Promise<Platform[]> {
      return new Promise((resolve, reject) => {
        platformApi
          .getFilesystemPlatforms()
          .then(({ data: platforms }) => {
            this.filesystemPlatforms = platforms;
            resolve(platforms);
          })
          .catch((error) => {
            console.error(error);
            reject(toError(error));
          });
      });
    },
    set(platforms: Platform[]) {
      this.allPlatforms = platforms;
    },
    add(platform: Platform) {
      this.allPlatforms.push(platform);
      this._reorder();
    },
    update(platform: Platform) {
      const index = this.allPlatforms.findIndex((p) => p.id === platform.id);
      this.allPlatforms[index] = platform;
      this._reorder();
    },
    has(id: number) {
      return this.allPlatforms.some((p) => p.id == id);
    },
    remove(platform: Platform) {
      this.allPlatforms = this.allPlatforms.filter((p) => {
        return p.slug !== platform.slug;
      });
    },
    get(platformId: number) {
      return this.allPlatforms.find((p) => p.id === platformId);
    },
    reset() {
      this.allPlatforms = [] as Platform[];
      this.filesystemPlatforms = [] as Platform[];
      this.filterText = "";
    },
  },
});
