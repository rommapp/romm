// Native attributes a component may forward to a DOM root. `id` and most
// handlers are left out: they collide with numeric `id` props and same-named emits.
//
// The members are declared in the interface body, not inherited: Storybook's
// docgen only treats props declared there as global and keeps them out of each
// component's props table. Plain attributes (aria-*, role, title, ...) need no
// entry: `htmlAttributes` in tsconfig.app.json lets strict templates skip them.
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
