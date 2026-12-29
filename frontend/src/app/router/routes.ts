import type { Component } from "vue";

export type RouteViewLoader = () => Promise<Component>;

const pageFiles = import.meta.glob<Component>("../**/*.page.vue");

/**
 * Load the page for a URL from the folder named after it: `/rom/:rom/ejs` is
 * the `.page.vue` file in `app/_rom/_ejs/`.
 */
export function pageAt(url: string): RouteViewLoader {
  const folders = url
    .split("/")
    .filter((part) => part && !part.startsWith(":"))
    .map((part) => `_${part}/`);
  const folder = `../${folders.join("")}`;
  const [file, ...others] = Object.keys(pageFiles).filter(
    (path) => path.slice(0, path.lastIndexOf("/") + 1) === folder,
  );
  if (!file || others.length) {
    throw new Error(
      `${url} needs one .page.vue file in app/${folders.join("")}`,
    );
  }
  return pageFiles[file]!;
}

/** The path and page of a route whose folder is named after its URL. */
export const page = (path: string) => ({ path, component: pageAt(path) });

export const notFoundComponent = pageAt("/not-found");

export const routeLayouts = {
  main: () => import("@/app/layouts/AppLayout.vue"),
  auth: () => import("@/app/layouts/AuthLayout.vue"),
  // Sub-layouts mounted inside AppLayout via grouping parent routes.
  // Each owns a section's chrome (sidebar / hero / etc.) and renders
  // the active child via `<router-view />`.
  settings: () => import("@/app/layouts/SettingsLayout.vue"),
};
