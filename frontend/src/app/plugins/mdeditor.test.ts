// @vitest-environment-options { "settings": { "disableCSSFileLoading": true, "disableJavaScriptFileLoading": true, "handleDisabledFileLoadingAsSuccess": true } }
import { flushPromises, mount } from "@vue/test-utils";
import { MdPreview } from "md-editor-v3";
import { describe, expect, it, vi } from "vitest";
import type { Component } from "vue";
import Preview from "@/app/components/shared/markdownPreview";

async function render(
  markdown: string,
  // The production preview already turns off every CDN renderer (withoutCdn).
  component: Component = Preview,
  props: Record<string, unknown> = {},
): Promise<HTMLElement> {
  const wrapper = mount(component, {
    // Skip image zoom: its debounced document lookup can outlive the test environment.
    props: {
      id: "mdeditor-test",
      modelValue: markdown,
      noImgZoomIn: true,
      ...props,
    },
    attachTo: document.body,
  });
  await vi.waitFor(() => {
    expect(wrapper.find(".md-editor-preview").element.innerHTML).not.toBe("");
  });
  await flushPromises();
  const preview = wrapper.find(".md-editor-preview").element as HTMLElement;
  wrapper.unmount();
  return preview;
}

// The bare import resolves to ./mdeditor through the alias, so this is what every caller gets.
describe("md-editor-v3", () => {
  it("renders raw HTML in markdown", async () => {
    const preview = await render('line<br>next\n\n<img src="/shot.png">');

    expect(preview.querySelector("br")).not.toBeNull();
    expect(preview.querySelector('img[src="/shot.png"]')).not.toBeNull();
    expect(preview.textContent).not.toContain("<img");
  });

  it("strips script and event handlers from raw HTML", async () => {
    const preview = await render(
      '<img src="/x.png" onerror="alert(1)">\n\n<script>alert(2)</script>',
    );

    const img = preview.querySelector('img[src="/x.png"]');
    expect(img).not.toBeNull();
    expect(img?.hasAttribute("onerror")).toBe(false);
    expect(preview.querySelector("script")).toBeNull();
  });

  it("shows a framed page as a link", async () => {
    const preview = await render(
      'before\n\n<iframe src="https://example.org/page" allow="camera" width="100"></iframe>\n\ninline <iframe src="/api/raw">x</iframe> after',
    );

    expect(preview.querySelector("iframe")).toBeNull();
    const links = [...preview.querySelectorAll("a")];
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "https://example.org/page",
      new URL("/api/raw", document.baseURI).href,
    ]);
    expect(links.every((link) => link.rel.includes("noopener"))).toBe(true);
    expect(preview.textContent).toContain("after");
  });

  it.each([
    "https://www.youtube.com/embed/abc?start=3",
    "//player.bilibili.com/player.html?bvid=1",
    "https://player.vimeo.com/video/1",
  ])("keeps the video player %s, sandboxed", async (src) => {
    const preview = await render(
      `<iframe width="560" height="315" src="${src}" title="Boss" allow="camera; microphone" onload="alert(1)" allowfullscreen></iframe>`,
    );

    const frame = preview.querySelector("iframe");
    expect(frame?.src).toBe(new URL(src, "https://x.invalid").href);
    expect(frame?.getAttribute("width")).toBe("560");
    expect(frame?.title).toBe("Boss");
    expect(frame?.getAttribute("sandbox")).toContain("allow-scripts");
    expect(frame?.getAttribute("sandbox")).not.toContain("top-navigation");
    expect(frame?.getAttribute("allow")).not.toMatch(/camera|microphone/);
    expect(frame?.hasAttribute("onload")).toBe(false);
  });

  it.each([
    "https://www.youtube.com/redirect?q=https://example.org",
    "https://www.youtube.com.example.org/embed/abc",
    "https://example.org@www.youtube.com:8443/embed/abc",
    "javascript:alert(1)",
    "data:text/html,x",
  ])("does not frame %s", async (src) => {
    const preview = await render(`text\n\n<iframe src="${src}"></iframe>`);

    expect(preview.querySelector("iframe")).toBeNull();
    expect(preview.querySelector('a[href^="javascript:"]')).toBeNull();
    expect(preview.querySelector('a[href^="data:"]')).toBeNull();
  });

  it("shows the rest of a note beside a frame of an unknown one-word host", async () => {
    const preview = await render(
      'before\n\n<iframe src="https://constructor/"></iframe>',
    );

    expect(preview.textContent).toContain("before");
    expect(preview.querySelector("a")?.href).toBe("https://constructor/");
  });

  it("renders echarts fences as code without loading echarts", async () => {
    const preview = await render(
      '```echarts\n{ "series": [] }\n```',
      MdPreview,
      {
        // The bare preview, so it is the plugin and not the noEcharts switch that keeps
        // echarts from loading. The other renderers are switched off to keep unpkg out.
        noHighlight: true,
        noKatex: true,
        noMermaid: true,
      },
    );

    expect(preview.querySelector("code")?.textContent).toContain("series");
    expect(preview.querySelector(".md-editor-echarts")).toBeNull();
    expect(document.querySelector('script[src*="echarts"]')).toBeNull();
  });
});
