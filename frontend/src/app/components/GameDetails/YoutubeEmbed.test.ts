import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import YoutubeEmbed from "@/app/components/GameDetails/YoutubeEmbed.vue";
import storeHeartbeat from "@/app/stores/heartbeat";
import { claimMedia, releaseMedia } from "@/lib/utils/releaseMedia";

vi.mock("vue-i18n");

type Player = { postMessage: ReturnType<typeof vi.fn> };
type EmbedWrapper = VueWrapper & { player: Player };

const mounted: VueWrapper[] = [];

// The test DOM loads no iframe pages, so each frame gets a stand-in window
// that records what the page posts to the player.
function mountEmbed(props: { suspended?: boolean } = {}): EmbedWrapper {
  const wrapper = mount(YoutubeEmbed, {
    props: { videoId: "abc123", title: "YouTube", ...props },
    attachTo: document.body,
  });
  const player: Player = { postMessage: vi.fn() };
  Object.defineProperty(wrapper.get("iframe").element, "contentWindow", {
    value: player,
  });
  mounted.push(wrapper);
  return Object.assign(wrapper, { player });
}

// Posts what the player sends after the "listening" handshake.
function playerSays(
  wrapper: EmbedWrapper,
  data: unknown,
  origin = "https://www.youtube.com",
) {
  window.dispatchEvent(
    new MessageEvent("message", {
      data: JSON.stringify(data),
      origin,
      source: wrapper.player as unknown as Window,
    }),
  );
}

function sentCommands(wrapper: EmbedWrapper) {
  return wrapper.player.postMessage.mock.calls
    .map(
      ([msg]) => JSON.parse(msg as string) as { event: string; func?: string },
    )
    .filter((msg) => msg.event === "command")
    .map((msg) => msg.func);
}

beforeEach(() => setActivePinia(createPinia()));
afterEach(() => mounted.splice(0).forEach((w) => w.unmount()));

describe("YoutubeEmbed", () => {
  it("loads the player lazily through the base URL with the JS API on", () => {
    const heartbeat = storeHeartbeat();
    heartbeat.value = {
      ...heartbeat.value,
      FRONTEND: {
        ...heartbeat.value.FRONTEND,
        YOUTUBE_BASE_URL: "https://yt.example",
      },
    };
    const frame = mountEmbed().get("iframe");
    const src = new URL(frame.attributes("src")!);

    expect(`${src.origin}${src.pathname}`).toBe(
      "https://yt.example/embed/abc123",
    );
    expect(src.searchParams.get("enablejsapi")).toBe("1");
    expect(frame.attributes("loading")).toBe("lazy");
    expect(frame.attributes("credentialless")).toBeDefined();
  });

  it("tells the player it is listening once the frame loads", async () => {
    const wrapper = mountEmbed();

    await wrapper.get("iframe").trigger("load");

    expect(
      JSON.parse(wrapper.player.postMessage.mock.calls[0]![0] as string),
    ).toMatchObject({
      event: "listening",
    });
    expect(wrapper.player.postMessage.mock.calls[0]![1]).toBe(
      "https://www.youtube.com",
    );
  });

  it("toggles playback from the host button", async () => {
    const wrapper = mountEmbed();

    await wrapper.get("button").trigger("click");
    playerSays(wrapper, { event: "onStateChange", info: 1 });
    await nextTick();
    await wrapper.get("button").trigger("click");

    expect(sentCommands(wrapper)).toEqual(["playVideo", "pauseVideo"]);
  });

  it("ignores state messages from another origin", async () => {
    const wrapper = mountEmbed();

    playerSays(
      wrapper,
      { event: "onStateChange", info: 1 },
      "https://evil.example",
    );
    await nextTick();
    await wrapper.get("button").trigger("click");

    expect(sentCommands(wrapper)).toEqual(["playVideo"]);
  });

  it("pauses when a local clip starts playing", () => {
    const wrapper = mountEmbed();
    playerSays(wrapper, {
      event: "infoDelivery",
      info: { playerState: 1 },
    });

    const clip = document.createElement("video");
    vi.spyOn(clip, "load").mockImplementation(() => undefined);
    claimMedia(clip, vi.fn());

    expect(sentCommands(wrapper)).toEqual(["pauseVideo"]);
    releaseMedia(clip);
  });

  it("releases a local clip when it starts playing", () => {
    const clip = document.createElement("video");
    clip.setAttribute("src", "/clip.mp4");
    vi.spyOn(clip, "load").mockImplementation(() => undefined);
    const onRelease = vi.fn();
    claimMedia(clip, onRelease);

    playerSays(mountEmbed(), { event: "onStateChange", info: 1 });

    expect(clip.hasAttribute("src")).toBe(false);
    expect(onRelease).toHaveBeenCalledTimes(1);
  });

  it("pauses when its panel is hidden", async () => {
    const wrapper = mountEmbed();

    await wrapper.setProps({ suspended: true });

    expect(sentCommands(wrapper)).toEqual(["pauseVideo"]);
  });
});
