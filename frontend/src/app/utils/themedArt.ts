import { computed } from "vue";
import {
  activeAccent,
  isBrandPurple,
  themeColor,
} from "@/app/utils/themePalette";
import backdropSvg from "/assets/auth_background.svg?raw";
import backdropStaticSvg from "/assets/auth_background_static.svg?raw";
import avatarSvg from "/assets/default/user.svg?raw";
import logoSvg from "/assets/isotipo.svg?raw";
import wordmarkSvg from "/assets/logotipo.svg?raw";

const ART = {
  avatar: { path: "/assets/default/user.svg", svg: avatarSvg },
  backdrop: { path: "/assets/auth_background.svg", svg: backdropSvg },
  backdropStatic: {
    path: "/assets/auth_background_static.svg",
    svg: backdropStaticSvg,
  },
  logo: { path: "/assets/isotipo.svg", svg: logoSvg },
  wordmark: { path: "/assets/logotipo.svg", svg: wordmarkSvg },
};

export function svgToDataUri(svg: string): string {
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

function recolor(svg: string): string {
  return svg.replace(/#[0-9a-f]{6}\b/gi, (color) =>
    isBrandPurple(color) ? themeColor(color) : color,
  );
}

/** Image URLs for the bundled brand art, recolored to the active accent. */
export const themedArt = computed(() => {
  const url = ({ path, svg }: { path: string; svg: string }) =>
    activeAccent.value ? svgToDataUri(recolor(svg)) : path;
  return {
    avatar: url(ART.avatar),
    backdrop: url(ART.backdrop),
    backdropStatic: url(ART.backdropStatic),
    logo: url(ART.logo),
    wordmark: url(ART.wordmark),
  };
});
