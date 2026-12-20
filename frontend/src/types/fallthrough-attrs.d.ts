// Native attributes a component may forward to a DOM root. `id` and most
// handlers are left out: they collide with numeric `id` props and same-named emits.
import type {
  AnchorHTMLAttributes,
  AriaAttributes,
  ButtonHTMLAttributes,
} from "vue";

declare module "vue" {
  // Storybook docgen hides a prop as global only when it is declared here, not inherited.
  interface ComponentCustomProps {
    "aria-activedescendant"?: AriaAttributes["aria-activedescendant"];
    "aria-atomic"?: AriaAttributes["aria-atomic"];
    "aria-autocomplete"?: AriaAttributes["aria-autocomplete"];
    "aria-busy"?: AriaAttributes["aria-busy"];
    "aria-checked"?: AriaAttributes["aria-checked"];
    "aria-colcount"?: AriaAttributes["aria-colcount"];
    "aria-colindex"?: AriaAttributes["aria-colindex"];
    "aria-colspan"?: AriaAttributes["aria-colspan"];
    "aria-controls"?: AriaAttributes["aria-controls"];
    "aria-current"?: AriaAttributes["aria-current"];
    "aria-describedby"?: AriaAttributes["aria-describedby"];
    "aria-details"?: AriaAttributes["aria-details"];
    "aria-disabled"?: AriaAttributes["aria-disabled"];
    "aria-dropeffect"?: AriaAttributes["aria-dropeffect"];
    "aria-errormessage"?: AriaAttributes["aria-errormessage"];
    "aria-expanded"?: AriaAttributes["aria-expanded"];
    "aria-flowto"?: AriaAttributes["aria-flowto"];
    "aria-grabbed"?: AriaAttributes["aria-grabbed"];
    "aria-haspopup"?: AriaAttributes["aria-haspopup"];
    "aria-hidden"?: AriaAttributes["aria-hidden"];
    "aria-invalid"?: AriaAttributes["aria-invalid"];
    "aria-keyshortcuts"?: AriaAttributes["aria-keyshortcuts"];
    "aria-label"?: AriaAttributes["aria-label"];
    "aria-labelledby"?: AriaAttributes["aria-labelledby"];
    "aria-level"?: AriaAttributes["aria-level"];
    "aria-live"?: AriaAttributes["aria-live"];
    "aria-modal"?: AriaAttributes["aria-modal"];
    "aria-multiline"?: AriaAttributes["aria-multiline"];
    "aria-multiselectable"?: AriaAttributes["aria-multiselectable"];
    "aria-orientation"?: AriaAttributes["aria-orientation"];
    "aria-owns"?: AriaAttributes["aria-owns"];
    "aria-placeholder"?: AriaAttributes["aria-placeholder"];
    "aria-posinset"?: AriaAttributes["aria-posinset"];
    "aria-pressed"?: AriaAttributes["aria-pressed"];
    "aria-readonly"?: AriaAttributes["aria-readonly"];
    "aria-relevant"?: AriaAttributes["aria-relevant"];
    "aria-required"?: AriaAttributes["aria-required"];
    "aria-roledescription"?: AriaAttributes["aria-roledescription"];
    "aria-rowcount"?: AriaAttributes["aria-rowcount"];
    "aria-rowindex"?: AriaAttributes["aria-rowindex"];
    "aria-rowspan"?: AriaAttributes["aria-rowspan"];
    "aria-selected"?: AriaAttributes["aria-selected"];
    "aria-setsize"?: AriaAttributes["aria-setsize"];
    "aria-sort"?: AriaAttributes["aria-sort"];
    "aria-valuemax"?: AriaAttributes["aria-valuemax"];
    "aria-valuemin"?: AriaAttributes["aria-valuemin"];
    "aria-valuenow"?: AriaAttributes["aria-valuenow"];
    "aria-valuetext"?: AriaAttributes["aria-valuetext"];

    autofocus?: ButtonHTMLAttributes["autofocus"];
    contenteditable?: HTMLAttributes["contenteditable"];
    dir?: HTMLAttributes["dir"];
    draggable?: HTMLAttributes["draggable"];
    form?: ButtonHTMLAttributes["form"];
    hidden?: HTMLAttributes["hidden"];
    inert?: HTMLAttributes["inert"];
    lang?: HTMLAttributes["lang"];
    rel?: AnchorHTMLAttributes["rel"];
    role?: HTMLAttributes["role"];
    spellcheck?: HTMLAttributes["spellcheck"];
    tabindex?: HTMLAttributes["tabindex"];
    title?: HTMLAttributes["title"];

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
