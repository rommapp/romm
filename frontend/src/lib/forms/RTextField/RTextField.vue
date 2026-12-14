<script setup lang="ts">
// RTextField: native `<input>` wrapped in a styled
// field container. Four visual variants (`outlined` (default),
// `filled`, `underlined`, `plain`) and three densities driving the
// row height via CSS vars.
//
// `prefix-label` keeps the two v2-specific label layouts working:
//
//   • "stacked": label above the field, left-aligned, small/muted.
//     Used in dialogs and Settings forms.
//   • "inline": label inside the field as a left "well", uppercase
//     chip-style. Used in tight popovers and menu searches.
//
// Validation is local: `rules` is a list of `(v) => true | string`
// functions; the first failing rule's message shows under the field.
// Rules run on blur and on subsequent edits (no flash on first keystroke).
// `validate()` is exposed for the future RForm to call.
//
// Loading replaces the trailing append-inner content with a spinner;
// clearable shows an × that wipes the value (focus is preserved).
import {
  type HTMLAttributes,
  computed,
  getCurrentInstance,
  nextTick,
  onMounted,
  ref,
  useAttrs,
  useSlots,
  watchEffect,
} from "vue";
import { useChromeLabels } from "@/lib/a11y/chromeLabels";
import { TONE_MAP } from "@/lib/style/tokenMaps";
import { focusFromInput } from "@/utils/autofocus";
import RIcon from "../../primitives/RIcon/RIcon.vue";
import RProgressCircular from "../../primitives/RProgressCircular/RProgressCircular.vue";
import RTooltip from "../../structural/RTooltip/RTooltip.vue";
import { useRFormRegistration } from "../RForm/context";

defineOptions({ inheritAttrs: false });

// `any` (not `unknown`) so call sites can write narrow signatures like
// `(v: string) => true | string` without TS rejecting on variance. The
// downside (rule callers seeing `any`) matches existing project rule
// arrays.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Rule = (value: any) => true | string;

interface Props {
  modelValue?: string | number | null | undefined;
  label?: string | undefined;
  placeholder?: string | undefined;
  type?: string;
  /** Native input length cap. */
  maxlength?: number | undefined;
  variant?: "outlined" | "filled" | "underlined" | "plain" | undefined;
  density?: "default" | "comfortable" | "compact" | undefined;
  prependInnerIcon?: string | undefined;
  appendInnerIcon?: string | undefined;
  /** Tooltip text shown on hover/focus over the prepend-inner
   *  adornment. Useful for clickable adornments (copy buttons, etc.)
   *  to label their action. */
  prependInnerTooltip?: string | undefined;
  /** Tooltip text shown on hover/focus over the append-inner
   *  adornment. The canonical use is the password-reveal eye icon. */
  appendInnerTooltip?: string | undefined;
  /** Accessible name for the interactive prepend-inner adornment button.
   *  Falls back to `prependInnerTooltip`. */
  prependInnerLabel?: string | undefined;
  /** Accessible name for the interactive append-inner adornment button.
   *  Falls back to `appendInnerTooltip`. */
  appendInnerLabel?: string | undefined;
  autocomplete?: string | undefined;
  name?: string | undefined;
  rules?: Rule[] | undefined;
  hint?: string | undefined;
  hideDetails?: boolean | "auto" | undefined;
  required?: boolean;
  disabled?: boolean;
  readonly?: boolean;
  loading?: boolean;
  clearable?: boolean;
  autofocus?: boolean;
  error?: boolean;
  errorMessages?: string | string[] | undefined;
  /** "stacked": label above; "inline": label as a left well. */
  prefixLabel?: "stacked" | "inline" | undefined;
  /** Accent for focus + clearable hover. Defaults to brand-primary. */
  color?: string;
  /** Force the focused appearance regardless of the input's own focus
   *  state. Used by wrappers (RDateField, popover activators) that move
   *  real focus into a teleported panel but still want the field to read
   *  as active. Additive: internal focus also triggers the look. */
  focused?: boolean | undefined;
  /** Render as a `<textarea>` instead of `<input>`. Drops the fixed
   *  height in favour of a `rows`-driven min-height; everything else
   *  (variants, density, validation, clearable, labels) keeps working. */
  multiline?: boolean;
  /** Initial visible rows when `multiline`. Default 4. */
  rows?: number;
  /** Switch the input's typography to a monospaced "code surface" look
   *  (mono family + tighter font-size). Use when the field holds code,
   *  JSON, hashes, or any payload where character-aligned reading
   *  matters. Affects the input/textarea only, labels keep the regular
   *  family so the chrome still reads as a normal form field. */
  mono?: boolean;
  /** Small context line rendered just below the field box (above the
   *  details/error row). Mono-styled: used for file paths, URLs,
   *  hashes, or any "this is where the value resolves to" hint that
   *  pairs with the field's value. The `#subtitle` slot wins over the
   *  prop when both are provided; use the slot to drop in an icon. */
  subtitle?: string | undefined;
  /** Muted text after the value, before any append adornment (a unit, a
   *  result count). Single-line only. */
  suffix?: string | undefined;
  /** Native `inputmode`, `min` and `step` on the `<input>`. */
  inputmode?: HTMLAttributes["inputmode"] | undefined;
  min?: number | string | undefined;
  step?: number | string | undefined;
  /** Wires the native input as a combobox owning a popup, putting the role
   *  on the input rather than the outer element (a `<label>` when this field
   *  owns its visible label). Single-line only: `role="combobox"` is not
   *  valid on a `<textarea>`. */
  popup?:
    | {
        /** `id` of the popup element. Omit while it is unmounted, so
         *  `aria-controls` never points at an element that is not there. */
        controls?: string | undefined;
        expanded: boolean;
        kind: "dialog" | "listbox" | "grid";
        /** `id` of the option the popup's keyboard navigation is on. */
        activedescendant?: string | undefined;
      }
    | undefined;
}

const props = withDefaults(defineProps<Props>(), {
  modelValue: undefined,
  label: undefined,
  placeholder: undefined,
  maxlength: undefined,
  type: "text",
  variant: "outlined",
  density: "comfortable",
  prependInnerIcon: undefined,
  appendInnerIcon: undefined,
  prependInnerTooltip: undefined,
  appendInnerTooltip: undefined,
  prependInnerLabel: undefined,
  appendInnerLabel: undefined,
  autocomplete: undefined,
  name: undefined,
  rules: () => [],
  hint: undefined,
  hideDetails: "auto",
  required: false,
  disabled: false,
  readonly: false,
  loading: false,
  clearable: false,
  autofocus: false,
  error: false,
  errorMessages: () => [],
  prefixLabel: undefined,
  color: "primary",
  focused: undefined,
  multiline: false,
  rows: 4,
  mono: false,
  subtitle: undefined,
  suffix: undefined,
  inputmode: undefined,
  min: undefined,
  step: undefined,
  popup: undefined,
});

const labels = useChromeLabels();

const showRequiredTip = computed(
  () =>
    props.required &&
    !props.disabled &&
    !props.readonly &&
    String(props.modelValue ?? "") === "",
);

watchEffect(() => {
  if (props.multiline && props.popup) {
    console.error(
      "[RTextField] `popup` is ignored when `multiline` is set: role=combobox is not valid on a <textarea>.",
    );
  }
});

const emit = defineEmits<{
  (e: "update:modelValue", value: string): void;
  (e: "focus", evt: FocusEvent): void;
  (e: "blur", evt: FocusEvent): void;
  (e: "clear"): void;
  /** Fired when the user clicks the prepend-inner adornment (icon or
   *  slot content). Makes the adornment behave as a button when a
   *  parent subscribes: used by password-reveal eye icons, copy
   *  buttons, etc. */
  (e: "click:prepend-inner", evt: MouseEvent): void;
  (e: "click:append-inner", evt: MouseEvent): void;
}>();

const slots = useSlots();
const attrs = useAttrs();

// Listeners stay on the root so a click anywhere in the field reaches them.
const isRootAttr = (key: string) =>
  key === "class" ||
  key === "style" ||
  key.startsWith("data-") ||
  /^on[A-Z]/.test(key);
const rootAttrs = computed(() =>
  Object.fromEntries(Object.entries(attrs).filter(([k]) => isRootAttr(k))),
);
const inputAttrs = computed(() =>
  Object.fromEntries(Object.entries(attrs).filter(([k]) => !isRootAttr(k))),
);
const inputRef = ref<HTMLInputElement | HTMLTextAreaElement | null>(null);
// Stable id for `aria-describedby`. The instance uid is unique per mounted
// component, which is plenty for aria wiring.
const fieldId = `r-tf-${getCurrentInstance()?.uid ?? Math.random().toString(36).slice(2)}`;

// ── Tone resolver: same vocabulary as the rest of the lib ─────
const resolvedColor = computed<string>(
  () => TONE_MAP[props.color] ?? props.color ?? TONE_MAP.primary,
);

// ── Focus state ─────────────────────────────────────────────────
const internalFocused = ref(false);
// External `focused` prop is additive: wrappers (RDateField) keep the
// focused look while the real focus lives in a teleported panel.
const focusedAppearance = computed(
  () => internalFocused.value || !!props.focused,
);
function onFocus(evt: FocusEvent) {
  internalFocused.value = true;
  emit("focus", evt);
}
function onBlur(evt: FocusEvent) {
  internalFocused.value = false;
  // First blur dirties the field; from then on, rules run live so the
  // user gets responsive feedback (rather than waiting for another blur).
  dirty.value = true;
  emit("blur", evt);
}

// ── Validation ──────────────────────────────────────────────────
const dirty = ref(false);
const internalErrors = computed<string[]>(() => {
  if (!dirty.value) return [];
  for (const r of props.rules ?? []) {
    const v = r(props.modelValue);
    // Show only the first failing rule.
    if (v !== true && typeof v === "string" && v.length) return [v];
  }
  return [];
});

/** Returns true if the field is valid right now; safe to call from RForm. */
function validate(): boolean {
  dirty.value = true;
  return internalErrors.value.length === 0 && !props.error;
}
function reset() {
  dirty.value = false;
}
defineExpose({ validate, reset, focus: () => focusFromInput(inputRef.value) });

// Auto-enrol with an ancestor RForm so `form.validate()` reaches us.
// No-op when used outside a form.
useRFormRegistration({
  validate,
  reset,
  el: () => inputRef.value,
  validity: () => !hasError.value,
});

// ── Derived state ───────────────────────────────────────────────
const externalMessages = computed<string[]>(() => {
  const m = props.errorMessages;
  if (Array.isArray(m)) return m;
  return m ? [m] : [];
});
const allMessages = computed<string[]>(() => [
  ...externalMessages.value,
  ...internalErrors.value,
]);
const hasError = computed(
  () =>
    props.error ||
    externalMessages.value.length > 0 ||
    internalErrors.value.length > 0,
);
const detailText = computed(() => {
  if (allMessages.value.length) return allMessages.value[0];
  if (props.hint) return props.hint;
  return "";
});
const showDetails = computed(() => {
  if (props.hideDetails === true) return false;
  if (props.hideDetails === "auto") return !!detailText.value;
  return true;
});

const hasValue = computed(
  () => props.modelValue != null && String(props.modelValue).length > 0,
);
const showClear = computed(
  () =>
    props.clearable &&
    hasValue.value &&
    !props.disabled &&
    !props.readonly &&
    !props.loading,
);
const showLoading = computed(() => !!props.loading);

function onInput(evt: Event) {
  const v = (evt.target as HTMLInputElement | HTMLTextAreaElement).value;
  emit("update:modelValue", v);
}
function clear() {
  emit("update:modelValue", "");
  emit("clear");
  // Keep focus on the input so the user can keep typing.
  void nextTick(() => focusFromInput(inputRef.value));
}

onMounted(() => {
  // `preventScroll` because an autofocused field often lives in a panel
  // that a positioner (floating-ui) only places after mount, letting the
  // UA scroll to its pre-placement box would yank the page.
  if (props.autofocus) focusFromInput(inputRef.value, { preventScroll: true });
});

// Slot shape helpers: drives whether to render the prepend / append
// regions at all (an empty region adds left/right padding for nothing).
const hasPrependInner = computed(
  () => !!props.prependInnerIcon || !!slots["prepend-inner"],
);
const hasAppendInner = computed(
  () =>
    !!props.appendInnerIcon ||
    !!slots["append-inner"] ||
    showClear.value ||
    showLoading.value,
);

const inlineLabelOn = computed(() => props.prefixLabel === "inline");
const stackedLabelOn = computed(() => props.prefixLabel === "stacked");

const hasSubtitle = computed(() => !!props.subtitle || !!slots.subtitle);

// When `label` is set without a `prefixLabel`, we don't render a
// visible label: fall back to the label as placeholder + aria-label
// so the field still reads what it's for. Consumers wanting a visible
// label pass `prefixLabel="stacked"` or `"inline"`.
const effectivePlaceholder = computed(
  () => props.placeholder ?? (!props.prefixLabel ? props.label : undefined),
);
const effectiveAriaLabel = computed(
  () =>
    (attrs["aria-label"] as string | undefined) ??
    (!props.prefixLabel ? props.label : undefined),
);

// True when the parent is subscribed to a click on the adornment.
// `click:prepend-inner` / `click:append-inner` are declared emits, so
// Vue strips them from `useAttrs()`, we have to look at the raw
// vnode props (which always carry the parent's listener regardless of
// whether the child declared the event). We check several casing
// variants in case the parent passed the handler programmatically with
// a different key. When subscribed, the adornment renders as a
// focusable `<button>` with hover + cursor.
const instance = getCurrentInstance();
function hasListener(name: string): boolean {
  const props = instance?.vnode.props as Record<string, unknown> | null;
  if (!props) return false;
  const head = `on${name.charAt(0).toUpperCase()}`;
  const tail = name.slice(1);
  // verbatim → onClick:append-inner (Vue's actual template output)
  const verbatim = `${head}${tail}`;
  // kebab→camel inside the arg → onClick:appendInner
  const argCamel = `${head}${tail.replace(/-(\w)/g, (_, c) => c.toUpperCase())}`;
  // capitalised after the colon → onClick:Append-inner
  const colonCap = `${head}${tail.replace(/:(\w)/g, (_, c) => `:${c.toUpperCase()}`)}`;
  // no colon, camelCase tail → onClickAppend-inner
  const flat = `${head}${tail.replace(/:(\w)/g, (_, c) => c.toUpperCase())}`;
  return (
    !!props[verbatim] || !!props[argCamel] || !!props[colonCap] || !!props[flat]
  );
}
const prependInteractive = computed(() => hasListener("click:prepend-inner"));
const appendInteractive = computed(() => hasListener("click:append-inner"));

// Interactive adornments are real buttons; name them (label, else tooltip).
const prependAdornmentLabel = computed(
  () => props.prependInnerLabel ?? props.prependInnerTooltip,
);
const appendAdornmentLabel = computed(
  () => props.appendInnerLabel ?? props.appendInnerTooltip,
);

function onPrependInnerClick(evt: MouseEvent) {
  // Always emit: emit() is a no-op when nothing's subscribed. The
  // listener-detection above only governs the visual treatment
  // (button vs span, hover, focus ring); it must never block the
  // click from reaching the parent.
  emit("click:prepend-inner", evt);
}
function onAppendInnerClick(evt: MouseEvent) {
  emit("click:append-inner", evt);
}
</script>

<template>
  <!-- Wrapper is a <label> when we own the visible label (stacked /
       inline) so clicking the label focuses the input. Otherwise a
       plain <div> to avoid nested labels and `label-has-for` lints. -->
  <component
    :is="prefixLabel ? 'label' : 'div'"
    v-bind="rootAttrs"
    class="r-text-field"
    :class="[
      `r-text-field--variant-${variant}`,
      `r-text-field--density-${density}`,
      {
        'r-text-field--focused': focusedAppearance,
        'r-text-field--error': hasError,
        'r-text-field--disabled': disabled,
        'r-text-field--readonly': readonly,
        'r-text-field--has-value': hasValue,
        'r-text-field--stacked': stackedLabelOn,
        'r-text-field--inline': inlineLabelOn,
        'r-text-field--multiline': multiline,
        'r-text-field--mono': mono,
      },
    ]"
    :style="{ '--r-tf-color': resolvedColor }"
  >
    <!-- Stacked label sits above the field, left-aligned. -->
    <span
      v-if="stackedLabelOn"
      class="r-text-field__label r-text-field__label--stacked"
    >
      <slot name="prefix-label">{{ label }}</slot>
    </span>

    <!-- The field box. Borders / fills / underline live here, not on
         the wrapper, so the stacked label sits *outside* the chrome. -->
    <div class="r-text-field__field">
      <!-- Inline label = a left "well" inside the field. -->
      <span
        v-if="inlineLabelOn"
        class="r-text-field__label r-text-field__label--inline"
      >
        <slot name="prefix-label">{{ label }}</slot>
      </span>

      <!-- Prepend-inner adornment (left of the input). Renders as a
           `<button>` when the parent is subscribed to
           `click:prepend-inner` so it's keyboard-reachable and shows
           a hover state; otherwise a passive `<span>`. -->
      <component
        :is="prependInteractive ? 'button' : 'span'"
        v-if="hasPrependInner && !inlineLabelOn"
        class="r-text-field__adornment r-text-field__adornment--prepend"
        :class="{ 'r-text-field__adornment--interactive': prependInteractive }"
        :type="prependInteractive ? 'button' : undefined"
        :tabindex="prependInteractive ? 0 : undefined"
        :aria-label="prependInteractive ? prependAdornmentLabel : undefined"
        @mousedown.prevent
        @click="onPrependInnerClick"
      >
        <slot name="prepend-inner">
          <RIcon
            v-if="prependInnerIcon"
            :icon="prependInnerIcon"
            size="x-small"
          />
        </slot>
        <RTooltip
          v-if="prependInnerTooltip"
          activator="parent"
          :text="prependInnerTooltip"
          location="top"
        />
      </component>

      <!-- `multiline` swaps the native `<input>` for a `<textarea>` so
           the same chrome (variants, density, validation, clearable,
           labels) wraps multi-line text. The other branch is left as
           the more common single-line case so the template stays
           grep-friendly. The `autofocus` attribute is what RDialog looks
           for on open, so it lands here rather than on the close button. -->
      <!-- eslint-disable vuejs-accessibility/no-autofocus -- opt-in per call site -->
      <textarea
        v-if="multiline"
        ref="inputRef"
        class="r-text-field__input r-text-field__input--multiline"
        :value="modelValue ?? ''"
        :placeholder="effectivePlaceholder"
        :maxlength="maxlength"
        :name="name"
        :autocomplete="autocomplete"
        :autofocus="autofocus || undefined"
        :disabled="disabled"
        :readonly="readonly"
        :aria-required="required || undefined"
        :rows="rows"
        :aria-label="effectiveAriaLabel"
        :aria-invalid="hasError || undefined"
        :aria-describedby="showDetails ? `${fieldId}-details` : undefined"
        v-bind="inputAttrs"
        @input="onInput"
        @focus="onFocus"
        @blur="onBlur"
      />
      <input
        v-else
        ref="inputRef"
        class="r-text-field__input"
        :value="modelValue ?? ''"
        :type="type"
        :inputmode="inputmode"
        :min="min"
        :step="step"
        :placeholder="effectivePlaceholder"
        :maxlength="maxlength"
        :name="name"
        :autocomplete="autocomplete"
        :autofocus="autofocus || undefined"
        :disabled="disabled"
        :readonly="readonly"
        :aria-required="required || undefined"
        :aria-label="effectiveAriaLabel"
        :aria-invalid="hasError || undefined"
        :aria-describedby="showDetails ? `${fieldId}-details` : undefined"
        :role="popup ? 'combobox' : undefined"
        :aria-haspopup="popup?.kind"
        :aria-expanded="popup ? popup.expanded : undefined"
        :aria-controls="popup?.controls"
        :aria-activedescendant="popup?.activedescendant"
        v-bind="inputAttrs"
        @input="onInput"
        @focus="onFocus"
        @blur="onBlur"
      />
      <!-- eslint-enable vuejs-accessibility/no-autofocus -->

      <span v-if="suffix && !multiline" class="r-text-field__suffix">{{
        suffix
      }}</span>

      <!-- Append-inner adornment (right of the input). Loading +
           clearable take priority over user content. Interactive when
           a parent listens to `click:append-inner`. -->
      <component
        :is="
          appendInteractive && !showLoading && !showClear ? 'button' : 'span'
        "
        v-if="hasAppendInner"
        class="r-text-field__adornment r-text-field__adornment--append"
        :class="{
          'r-text-field__adornment--interactive':
            appendInteractive && !showLoading && !showClear,
        }"
        :type="
          appendInteractive && !showLoading && !showClear ? 'button' : undefined
        "
        :tabindex="
          appendInteractive && !showLoading && !showClear ? 0 : undefined
        "
        :aria-label="
          appendInteractive && !showLoading && !showClear
            ? appendAdornmentLabel
            : undefined
        "
        @mousedown.prevent
        @click="onAppendInnerClick"
      >
        <RProgressCircular
          v-if="showLoading"
          :size="16"
          :width="2"
          :color="resolvedColor"
          indeterminate
        />
        <button
          v-else-if="showClear"
          type="button"
          class="r-text-field__clear"
          tabindex="-1"
          :aria-label="labels.clear"
          @mousedown.prevent
          @click.stop="clear"
        >
          <RIcon icon="mdi-close-circle" size="x-small" />
        </button>
        <slot v-else name="append-inner">
          <RIcon
            v-if="appendInnerIcon"
            :icon="appendInnerIcon"
            size="x-small"
          />
        </slot>
        <RTooltip
          v-if="appendInnerTooltip && !showLoading && !showClear"
          activator="parent"
          :text="appendInnerTooltip"
          location="top"
        />
      </component>

      <!-- Stands in for the browser's own "fill out this field" bubble,
           which the form suppresses with `novalidate`. -->
      <RTooltip
        activator="parent"
        :text="labels.required"
        :disabled="!showRequiredTip"
        location="top"
      />

      <!-- Underline track: only painted for `underlined` variant.
           A child element rather than a border lets us animate the
           focus underline as a "draw-in from center". -->
      <span
        v-if="variant === 'underlined'"
        class="r-text-field__underline"
        aria-hidden="true"
      />
    </div>

    <!-- Subtitle: small mono context line just below the field box.
         Used for resolved paths, URLs, hashes, or any "this value
         points here" hint that pairs with the input. Sits between the
         field box and the details/error row so error messages always
         stay closest to the field. -->
    <div v-if="hasSubtitle" class="r-text-field__subtitle">
      <slot name="subtitle">{{ subtitle }}</slot>
    </div>

    <!-- Details row: error message, then hint as fallback. Always
         mounted when shown so the height transition is smooth. -->
    <div
      v-if="showDetails"
      :id="`${fieldId}-details`"
      class="r-text-field__details"
      :class="{ 'r-text-field__details--error': hasError }"
    >
      <slot name="details">{{ detailText }}</slot>
    </div>
  </component>
</template>

<style scoped>
/* ── Wrapper ───────────────────────────────────────────────────── */
.r-text-field {
  display: inline-flex;
  flex-direction: column;
  gap: var(--r-space-1);
  width: 100%;
  /* Density-driven field height. Padding hugs the input, adornments
     adjust per-side. */
  --r-tf-h: 40px;
  --r-tf-pad-x: 12px;
  --r-tf-radius: 8px;
  --r-tf-color: var(--r-color-brand-primary);
  color: var(--r-color-fg);
  font-family: inherit;
  /* `field-sizing: content` would let single-line shrink to content,
     but breaks placeholder visibility: stick with width: 100%. */
  text-align: start;
  /* Wrapper-level opacity transition so flipping `:disabled` eases
     instead of snapping. */
  transition: opacity var(--r-motion-med) var(--r-motion-ease-out);
}
.r-text-field--density-default {
  --r-tf-h: 48px;
  --r-tf-pad-x: 14px;
}
.r-text-field--density-comfortable {
  --r-tf-h: 40px;
  --r-tf-pad-x: 12px;
}
.r-text-field--density-compact {
  --r-tf-h: 32px;
  --r-tf-pad-x: 10px;
  --r-tf-radius: 6px;
}

/* ── Field box ─────────────────────────────────────────────────── */
.r-text-field__field {
  position: relative;
  display: inline-flex;
  align-items: center;
  width: 100%;
  height: var(--r-tf-h);
  border-radius: var(--r-tf-radius);
  background: transparent;
  border: 1px solid transparent;
  /* Slower & spring-eased so the hover halo and focus ring grow with
     a perceptible bloom instead of clipping. Background uses ease-out
     (no overshoot needed for fills); box-shadow uses the lib's spring
     curve so the halo "pops" into place. */
  transition:
    background var(--r-motion-med) var(--r-motion-ease-out),
    border-color var(--r-motion-med) var(--r-motion-ease-out),
    box-shadow var(--r-motion-med) cubic-bezier(0.34, 1.56, 0.64, 1);
}

/* ── Variants: outlined + filled (boxed) ───────────────────────── */
/* The two boxed variants share the same border + hover halo + focus
   halo vocabulary: the only difference is the resting background.
   Outlined picks the elevated bg; filled picks the warmer surface. */
.r-text-field--variant-outlined .r-text-field__field {
  border-color: var(--r-color-border);
  background: var(--r-color-bg-elevated);
}
.r-text-field--variant-filled .r-text-field__field {
  /* Borderless at rest: the warmer fill alone distinguishes it from
     outlined. Border kicks in on hover / focus, sharing the outlined
     vocabulary from there. */
  border-color: transparent;
  background: var(--r-color-surface);
}
.r-text-field--variant-outlined:not(
    .r-text-field--disabled,
    .r-text-field--readonly
  ):hover
  .r-text-field__field {
  border-color: var(--r-color-border-strong);
  /* Whisper-thin currentColor halo on hover, felt more than seen.
     Stays neutral (no brand) because the user hasn't committed yet. */
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--r-color-fg) 6%, transparent);
}
/* Filled hover: borderless, the whole pill lights up via a brand-tinted
   fill instead. Keeps the variant reading as a single solid element. */
.r-text-field--variant-filled:not(
    .r-text-field--disabled,
    .r-text-field--readonly
  ):hover
  .r-text-field__field {
  background: color-mix(
    in srgb,
    var(--r-tf-color) 8%,
    var(--r-color-surface-hover)
  );
}
/* Focused (= clicked-into, persistent): brand-coloured border + halo
   stays for as long as the field holds focus. The `:not(...:disabled)`
   chain bumps specificity above the hover rule so brand wins when the
   user hovers a focused field. */
.r-text-field--variant-outlined.r-text-field--focused:not(
    .r-text-field--disabled,
    .r-text-field--readonly
  )
  .r-text-field__field,
.r-text-field--variant-filled.r-text-field--focused:not(
    .r-text-field--disabled,
    .r-text-field--readonly
  )
  .r-text-field__field {
  border-color: var(--r-tf-color);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--r-tf-color) 22%, transparent);
}
.r-text-field--variant-filled.r-text-field--focused:not(
    .r-text-field--disabled,
    .r-text-field--readonly
  )
  .r-text-field__field {
  /* Slightly stronger brand tint than hover so the transition into
     focus reads as "deeper" rather than a step back. */
  background: color-mix(
    in srgb,
    var(--r-tf-color) 10%,
    var(--r-color-surface-hover)
  );
}

/* ── Variant: underlined ───────────────────────────────────────── */
.r-text-field--variant-underlined .r-text-field__field {
  border-radius: 0;
  background: transparent;
  border-bottom: 1px solid var(--r-color-border);
}
.r-text-field--variant-underlined:not(
    .r-text-field--disabled,
    .r-text-field--readonly
  ):hover
  .r-text-field__field {
  border-bottom-color: var(--r-color-border-strong);
}
.r-text-field__underline {
  position: absolute;
  /* physical: centered */
  left: 50%;
  bottom: -1px;
  width: 0;
  height: 2px;
  background: var(--r-tf-color);
  transform: translateX(-50%);
  transition: width var(--r-motion-med) cubic-bezier(0.34, 1.56, 0.64, 1);
  pointer-events: none;
}
.r-text-field--variant-underlined.r-text-field--focused:not(
    .r-text-field--readonly
  )
  .r-text-field__underline {
  width: 100%;
}

/* ── Variant: plain ────────────────────────────────────────────── */
.r-text-field--variant-plain .r-text-field__field {
  background: transparent;
  border-color: transparent;
}

/* ── Input ─────────────────────────────────────────────────────── */
.r-text-field__input {
  flex: 1 1 auto;
  min-width: 0;
  align-self: stretch;
  background: transparent;
  border: 0;
  outline: 0;
  padding: 0 var(--r-tf-pad-x);
  font: inherit;
  color: inherit;
  text-overflow: ellipsis;
  /* Native invalid state: kill the red glow so it doesn't fight ours. */
  box-shadow: none;
  /* Smooth padding when an adornment appears (clearable / loading
     toggle) and smooth colour fade when the field flips to disabled. */
  transition:
    padding var(--r-motion-fast) var(--r-motion-ease-out),
    color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-text-field__input::placeholder {
  color: var(--r-color-fg-faint);
  opacity: 1;
}
.r-text-field__input:disabled {
  color: var(--r-color-fg-muted);
  -webkit-text-fill-color: var(--r-color-fg-muted);
}
.r-text-field--disabled {
  opacity: var(--r-opacity-inactive);
  cursor: not-allowed;
}
.r-text-field--disabled .r-text-field__input {
  cursor: not-allowed;
}
/* Read-only: flat dashed chrome and muted text that ignore hover and pointer
   focus, so the value reads as shown rather than editable. Keyboard and
   gamepad focus keep the modality-gated outline below. */
.r-text-field--variant-outlined.r-text-field--readonly .r-text-field__field,
.r-text-field--variant-filled.r-text-field--readonly .r-text-field__field {
  border-style: dashed;
  border-color: var(--r-color-border);
  background: transparent;
}
.r-text-field--variant-underlined.r-text-field--readonly .r-text-field__field {
  border-bottom-style: dashed;
}
.r-text-field--readonly .r-text-field__input {
  color: var(--r-color-fg-muted);
  -webkit-text-fill-color: var(--r-color-fg-muted);
}

/* ── Multiline ─────────────────────────────────────────────────── */
/* Drop the fixed row height in favour of a `rows`-driven min-height.
   The textarea itself takes full width and is vertically resizable so
   power users can grow the body when editing long values. The append
   column anchors to the top corner, placing a clearable X mid-textarea
   would obscure the user's last line. */
.r-text-field--multiline .r-text-field__field {
  height: auto;
  align-items: flex-start;
  /* Hug the field edges symmetrically when the textarea is the only
     direct child: the row-aligned vertical centring we lost above is
     replaced by an inset that gives the caret room. */
  padding-block: 8px;
}
.r-text-field__input--multiline {
  /* Native textarea: line-height is the layout unit, not the field
     height. Allow vertical-only resize so the field box can grow with
     content without bleeding into adjacent rows. */
  align-self: stretch;
  resize: vertical;
  min-height: 60px;
  line-height: 1.5;
  /* Padding here owns top/bottom spacing, the field box covers left/
     right via the existing `--r-tf-pad-x`. */
  padding-block: 0;
  /* Textareas don't ellipsis; let the user scroll. */
  text-overflow: clip;
}
.r-text-field--multiline .r-text-field__adornment--append {
  align-self: flex-start;
  padding-top: 0;
}

/* ── Mono surface ──────────────────────────────────────────────── */
/* Code-surface mode: applies mono family and a slightly tighter
   font-size to the input/textarea only. Labels keep their regular
   family so the chrome still reads as a normal form field. */
.r-text-field--mono .r-text-field__input {
  font-family: var(--r-font-family-mono);
  font-size: 12px;
}

/* Trim inner padding when an adornment owns the side gap. Each side is
   handled independently so an append adornment (clearable X, loading
   spinner, custom #append-inner) only collapses end-padding, never
   start-padding. The earlier `:has(+ .r-text-field__adornment)` rule
   matched the input *adjacent to an append adornment* and incorrectly
   shrank start-padding, causing typed text to jump left the moment a
   clearable field gained a value. */
.r-text-field__field:has(.r-text-field__adornment--prepend)
  .r-text-field__input {
  padding-inline-start: 6px;
}
.r-text-field__field:has(.r-text-field__adornment--append)
  .r-text-field__input {
  padding-inline-end: 6px;
}

/* ── Suffix ────────────────────────────────────────────────────── */
.r-text-field__suffix {
  flex-shrink: 0;
  padding-inline-end: 6px;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* ── Adornments ────────────────────────────────────────────────── */
.r-text-field__adornment {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--r-color-fg-muted);
  padding: 0 var(--r-tf-pad-x);
  flex-shrink: 0;
  /* Pull the side padding in so the icon hugs the field edge. */
  padding-inline-end: 0;
  /* Base transition so the focused/blur colour swap eases for every
     adornment, not just the interactive variant. */
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-text-field__adornment--append {
  padding-inline-start: 0;
  padding-inline-end: var(--r-tf-pad-x);
}
.r-text-field--focused:not(.r-text-field--readonly) .r-text-field__adornment {
  color: var(--r-color-fg-secondary);
}

/* Interactive adornment: button-like affordance for password-reveal
   eyes, copy buttons, dropdown chevrons, etc. */
.r-text-field__adornment--interactive {
  appearance: none;
  background: transparent;
  border: 0;
  cursor: pointer;
  font: inherit;
  transition:
    color var(--r-motion-fast) var(--r-motion-ease-out),
    transform var(--r-motion-fast) cubic-bezier(0.34, 1.56, 0.64, 1);
}
.r-text-field__adornment--interactive:hover {
  color: var(--r-tf-color);
}
.r-text-field__adornment--interactive:active {
  transform: scale(0.92);
}

/* Clearable button: its own small hover state. `tabindex=-1` keeps
   it out of the tab order; the icon shows only when there's a value. */
.r-text-field__clear {
  appearance: none;
  background: transparent;
  border: 0;
  padding: 2px;
  cursor: pointer;
  color: var(--r-color-fg-muted);
  border-radius: 50%;
  transition:
    color var(--r-motion-fast) var(--r-motion-ease-out),
    background var(--r-motion-fast) var(--r-motion-ease-out),
    transform var(--r-motion-fast) cubic-bezier(0.34, 1.56, 0.64, 1);
}
.r-text-field__clear:hover {
  color: var(--r-tf-color);
  transform: scale(1.2);
}
.r-text-field__clear:active {
  transform: scale(0.92);
}

/* ── Error state ───────────────────────────────────────────────── */
.r-text-field--error.r-text-field--variant-outlined .r-text-field__field,
.r-text-field--error.r-text-field--variant-filled .r-text-field__field {
  border-color: var(--r-color-danger) !important;
}
.r-text-field--error.r-text-field--variant-underlined .r-text-field__field {
  border-bottom-color: var(--r-color-danger);
}
.r-text-field--error.r-text-field--variant-underlined .r-text-field__underline {
  background: var(--r-color-danger);
  width: 100%;
}
.r-text-field--error.r-text-field--focused .r-text-field__field {
  box-shadow: 0 0 0 3px
    color-mix(in srgb, var(--r-color-danger) 22%, transparent);
}

/* ── Details row ───────────────────────────────────────────────── */
.r-text-field__details {
  padding-inline: 4px;
  font-size: 11px;
  line-height: 1.3;
  color: var(--r-color-fg-muted);
  min-height: 14px;
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-text-field__details--error {
  color: var(--r-color-danger);
}

/* ── Subtitle row ──────────────────────────────────────────────── */
/* Mono context line: paths, URLs, hashes. Sits flush below the
   field box and aligns with the details row's padding so both rows
   read as the same "annotation gutter". `word-break: break-all` keeps
   long paths inside the field width instead of pushing the dialog. */
.r-text-field__subtitle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding-inline: 4px;
  font-family: var(--r-font-family-mono);
  font-size: 11px;
  line-height: 1.3;
  color: var(--r-color-fg-muted);
  word-break: break-all;
}

/* ── Label: shared base ───────────────────────────────────────── */
.r-text-field__label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--r-color-fg-muted);
  transition: color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-text-field--focused:not(.r-text-field--readonly) .r-text-field__label {
  color: var(--r-tf-color);
}
.r-text-field--error .r-text-field__label {
  color: var(--r-color-danger);
}

/* ── Stacked label: sits above the field ──────────────────────── */
.r-text-field__label--stacked {
  font-size: 12px;
  font-weight: var(--r-font-weight-medium);
  line-height: 1.2;
  align-self: flex-start;
  padding-inline-start: 2px;
  margin-bottom: var(--r-space-1);
}

/* ── Inline label: embedded left well ─────────────────────────── */
.r-text-field--inline .r-text-field__field {
  /* Pull the well flush to the field edge. */
  padding-inline-start: 0;
  overflow: hidden;
}
.r-text-field__label--inline {
  align-self: stretch;
  display: inline-flex;
  align-items: center;
  padding: 0 10px;
  background: var(--r-color-bg-elevated);
  border-inline-end: 1px solid var(--r-color-border);
  font-size: 11px;
  font-weight: var(--r-font-weight-bold);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--r-color-fg-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  transition:
    background var(--r-motion-fast) var(--r-motion-ease-out),
    border-right-color var(--r-motion-fast) var(--r-motion-ease-out),
    color var(--r-motion-fast) var(--r-motion-ease-out);
}
.r-text-field--inline.r-text-field--focused:not(.r-text-field--readonly)
  .r-text-field__label--inline {
  border-inline-end-color: var(--r-tf-color);
}
.r-text-field--inline.r-text-field--error .r-text-field__label--inline {
  border-inline-end-color: var(--r-color-danger);
}
.r-text-field--inline .r-text-field__input {
  padding-inline-start: 10px;
}

/* ── Focus ring: modality-gated ───────────────────────────────── */
/* `--focused` already paints a brand-tinted halo via box-shadow (with
   the spring transition). For keyboard / gamepad users we layer a
   thin outline on top so the ring meets WCAG's "visible focus" bar
   without changing the smooth box-shadow bloom. Outline is used
   intentionally here; it doesn't transition, but it doesn't need to:
   the box-shadow halo carries the motion. */
html[data-input="key"]
  .r-text-field:has(.r-text-field__input:focus)
  .r-text-field__field,
html[data-input="pad"]
  .r-text-field:has(.r-text-field__input:focus)
  .r-text-field__field {
  outline: 2px solid var(--r-tf-color);
  outline-offset: 2px;
}

/* ── Reduced motion ───────────────────────────────────────────── */
@media (prefers-reduced-motion: reduce) {
  .r-text-field,
  .r-text-field__field,
  .r-text-field__input,
  .r-text-field__adornment,
  .r-text-field__underline,
  .r-text-field__clear,
  .r-text-field__label,
  .r-text-field__details,
  .r-text-field__subtitle {
    transition: none;
  }
}
</style>
