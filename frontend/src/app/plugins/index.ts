import mitt from "mitt";
import type { App } from "vue";
import type { Events } from "@/app/types/emitter";
import i18n from "@/locales";
import pinia from "./pinia";

export function registerPlugins(app: App) {
  app.use(pinia).use(i18n).provide("emitter", mitt<Events>());
}
