import vue from "@vitejs/plugin-vue";
import { defineConfig, loadEnv } from "vite";
import mkcert from "vite-plugin-mkcert";
import { VitePWA } from "vite-plugin-pwa";
import vueDevTools from "vite-plugin-vue-devtools";
import { appAliases } from "./scripts/aliases";
import { pdfjsAssets } from "./scripts/pdfjsAssets";
import { platformIconManifest } from "./scripts/platformIconManifest";
import { playerIsolationHeaders } from "./scripts/playerIsolationHeaders";
import { precompress } from "./scripts/precompress";
import { previewAssets } from "./scripts/previewAssets";
import { trimMdiIcons } from "./scripts/trimMdiIcons";

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  // Load ENV variables from the parent directory and the current directory.
  const envPrefixes = ["VITE", "DEV"];
  const env = {
    ...loadEnv(mode, "../", envPrefixes),
    ...loadEnv(mode, "./", envPrefixes),
  };

  const backendPort = env.DEV_PORT ?? "5000";
  const httpsMode = env.DEV_HTTPS === "true";
  const pwaDevEnabled = env.DEV_PWA === "true";
  const vueDevtoolsEnabled = env.DEV_VUE_DEVTOOLS === "true";

  const proxyTarget = env.DEV_PROXY_TARGET || `http://127.0.0.1:${backendPort}`;
  const remote = Boolean(env.DEV_PROXY_TARGET);
  const upstream = {
    target: proxyTarget,
    changeOrigin: remote,
    secure: remote,
  };
  const proxy = {
    "/api": upstream,
    "^/(?:ws|netplay)": { ...upstream, ws: true },
    "/openapi.json": upstream,
    // The EasyRPG web player fetches each game file from games/<rom id>-<user id>/ beside itself.
    "^/assets/easyrpg/games/": {
      ...upstream,
      rewrite: (/** @type {string} */ path) =>
        path.replace(
          /^\/assets\/easyrpg\/games\/(\d+)-\d+\//,
          "/api/roms/$1/easyrpg/",
        ),
    },
    // Local dev serves covers from the frontend/assets symlink.
    ...(remote ? { "/assets/romm": upstream } : {}),
  };

  return {
    build: {
      // AudioWorklet.addModule is only dependable with a real URL, and Vite
      // inlines any asset under 4KB as a data: URI, so keep the worklet out.
      assetsInlineLimit: (filePath) =>
        filePath.endsWith("pico8AudioWorklet.js") ? false : undefined,
    },
    plugins: [
      vue(),
      VitePWA({
        injectRegister: null,
        useCredentials: true,
        manifest: {
          name: "RomM",
          short_name: "RomM",
          theme_color: "#2a0145",
          background_color: "#2a0145",
          // The artwork is full-bleed with the logo inside the safe zone, so
          // the same files serve as the launcher's maskable icon.
          icons: [192, 512].flatMap((size) =>
            ["any", "maskable"].map((purpose) => ({
              src: `/android-chrome-${size}x${size}.png`,
              sizes: `${size}x${size}`,
              type: "image/png",
              purpose,
            })),
          ),
        },
        devOptions: {
          enabled: pwaDevEnabled,
          type: "module",
        },
      }),
      pdfjsAssets(),
      precompress(),
      playerIsolationHeaders(),
      previewAssets(),
      platformIconManifest(),
      trimMdiIcons(),
      vueDevtoolsEnabled && vueDevTools(),
      httpsMode &&
        mkcert({
          savePath: "/app/.vite-plugin-mkcert",
          hosts: ["localhost", "127.0.0.1", "romm.dev"],
        }),
    ],
    // Prefixes dev too, not just the build's minify path. Never hand-write a
    // `-webkit-` twin: Lightning CSS keeps only the last of the pair.
    css: {
      transformer: "lightningcss",
      devSourcemap: true,
    },
    define: {
      "process.env": {},
      __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: true,
    },
    resolve: {
      alias: appAliases,
      extensions: [".js", ".json", ".jsx", ".mjs", ".ts", ".tsx", ".vue"],
    },
    server: {
      watch: {
        // Never crawl the served library resources: this path is a symlink
        // into the user's library (covers, screenshots) and can hold hundreds
        // of thousands of files, which OOMs the dev server's file watcher.
        ignored: [
          "**/assets/romm/resources/**",
          "**/assets/romm/resources",
          "**/assets/emulatorjs/**",
          "**/assets/ruffle/**",
          "**/assets/jsdos/**",
          "**/assets/pico8/**",
          "**/assets/gme/**",
          "**/assets/easyrpg/**",
          "**/assets/parchment/**",
        ],
      },
      proxy,
      port: httpsMode ? 8443 : 3000,
      strictPort: true,
      allowedHosts: ["localhost", "127.0.0.1", "romm.dev"],
      ...(httpsMode
        ? {
            https: {
              cert: "/app/.vite-plugin-mkcert/dev.pem",
              key: "/app/.vite-plugin-mkcert/dev-key.pem",
            },
          }
        : {}),
    },
    preview: {
      port: 4173,
      strictPort: true,
      proxy,
    },
  };
});
