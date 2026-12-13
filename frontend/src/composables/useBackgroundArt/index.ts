// useBackgroundArt
//
// The AppLayout's backdrop. A view sets its own art with `useBackgroundArt`;
// cards preview theirs on hover or focus with `useBackgroundArtPreview`.
// Uses provide/inject rather than a Pinia store because the state is purely
// presentational and doesn't need persistence.
import { useTimeoutFn } from "@vueuse/core";
import { inject, onScopeDispose, provide, ref } from "vue";

export type SetBackgroundArt = (url: string | null) => void;

export interface BackgroundArtPreview {
  preview: (url: string) => void;
  /** Returns to the view's art. Without one, the previewed art stays. */
  end: () => void;
}

interface BackgroundArtContext {
  set: (owner: symbol, url: string | null) => void;
  release: (owner: symbol) => void;
  preview: (owner: symbol, url: string) => void;
  end: (owner: symbol) => void;
}

export const BACKGROUND_ART_KEY = "r-set-background-art" as const;

function injectContext(): BackgroundArtContext | undefined {
  return inject<BackgroundArtContext | undefined>(
    BACKGROUND_ART_KEY,
    undefined,
  );
}

/** Sets the calling view's art, which it keeps until its scope is disposed. */
export function useBackgroundArt(): SetBackgroundArt {
  // Outside AppLayout (e.g. in Storybook) every call is a no-op.
  const context = injectContext();
  if (!context) return () => undefined;
  const owner = Symbol("background-art-view");
  onScopeDispose(() => context.release(owner));
  return (url) => context.set(owner, url);
}

/** Previews art over the view's own, for as long as a card is highlighted. */
export function useBackgroundArtPreview(): BackgroundArtPreview {
  const context = injectContext();
  if (!context) return { preview: () => undefined, end: () => undefined };
  const owner = Symbol("background-art-preview");
  onScopeDispose(() => context.end(owner));
  return {
    preview: (url) => context.preview(owner, url),
    end: () => context.end(owner),
  };
}

// Without a dwell, a cursor crossing the gallery starts one 700ms fade per
// card and they collide as flashes; the latest call wins after it.
const BG_HOVER_DWELL_MS = 80;

/** Provides the backdrop to descendants and returns the two cross-fading layers. */
export function provideBackgroundArt() {
  const layerA = ref<string | null>(null);
  const layerB = ref<string | null>(null);
  const activeLayer = ref<"a" | "b">("a");

  const swap = useTimeoutFn(
    (url: string | null) => {
      if (activeLayer.value === "a") {
        layerB.value = url;
        activeLayer.value = "b";
      } else {
        layerA.value = url;
        activeLayer.value = "a";
      }
    },
    BG_HOVER_DWELL_MS,
    { immediate: false },
  );

  function show(url: string | null) {
    const current = activeLayer.value === "a" ? layerA.value : layerB.value;
    if (current === url) {
      swap.stop();
      return;
    }
    swap.start(url);
  }

  let view: { owner: symbol; url: string | null } | null = null;
  let previewOwner: symbol | null = null;

  provide<BackgroundArtContext>(BACKGROUND_ART_KEY, {
    set(owner, url) {
      view = { owner, url };
      if (!previewOwner) show(url);
    },
    release(owner) {
      if (view?.owner === owner) view = null;
    },
    preview(owner, url) {
      previewOwner = owner;
      show(url);
    },
    end(owner) {
      if (previewOwner !== owner) return;
      previewOwner = null;
      if (view) show(view.url);
    },
  });

  return { layerA, layerB, activeLayer };
}
