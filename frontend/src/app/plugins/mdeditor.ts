import { config, XSSPlugin } from "md-editor-v3/lib/es/index.mjs";
import { renderEmbed } from "@/app/utils/markdownEmbeds";

export * from "md-editor-v3/lib/es/index.mjs";

config({
  editorExtensions: {
    screenfull: {
      instance: { isEnabled: false },
    },
    // Charts are off, and without an instance md-editor fetches echarts from unpkg on mount.
    echarts: {
      instance: {},
    },
  },
  // Release notes and user notes embed raw HTML (e.g. <img>); XSSPlugin sanitizes it.
  markdownItConfig(md) {
    md.set({ html: true });
  },
  markdownItPlugins(plugins) {
    return [
      ...plugins.filter((p) => p.type !== "echarts"),
      {
        type: "xss",
        plugin: XSSPlugin,
        options: {
          xss: {
            // A closing tag has nothing left to close: each opening tag is
            // replaced whole. Other tags go through the default rules.
            onTag: (
              name: string,
              html: string,
              { isClosing }: { isClosing?: boolean },
            ) => {
              if (name !== "iframe") return undefined;
              return isClosing ? "" : renderEmbed(html);
            },
          },
        },
      },
    ];
  },
});
