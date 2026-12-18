// Native attributes a component may forward to a DOM root. `id` and most
// handlers are left out: they collide with numeric `id` props and same-named emits.
//
// STORYBOOK: docgen lists any handler not declared directly below as a prop of
// every component. Inherited members don't count, so keep them in the body.
export {};

declare module "vue" {
  interface ComponentCustomProps {
    // Pointer and key handlers
    onBlur?: HTMLAttributes["onBlur"];
    onClick?: HTMLAttributes["onClick"];
    onKeydown?: HTMLAttributes["onKeydown"];
    onKeyup?: HTMLAttributes["onKeyup"];
    onLostpointercapture?: HTMLAttributes["onLostpointercapture"];
    onPointercancel?: HTMLAttributes["onPointercancel"];
    onPointerdown?: HTMLAttributes["onPointerdown"];
    onPointerup?: HTMLAttributes["onPointerup"];
    onWheel?: HTMLAttributes["onWheel"];
    // Volar camelizes bound attributes on components, so `:data-focus-key`
    // arrives as `dataFocusKey` while a static `data-state` stays kebab.
    [dataAttribute: `data${string}`]: unknown;
  }

  interface HTMLAttributes {
    [dataAttribute: `data-${string}`]: unknown;
  }
}
