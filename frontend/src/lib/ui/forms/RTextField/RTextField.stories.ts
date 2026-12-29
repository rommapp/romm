import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, within } from "storybook/test";
import { ref } from "vue";
import RButton from "@/lib/ui/primitives/RButton/RButton.vue";
import RTextField from "./RTextField.vue";

const meta: Meta<typeof RTextField> = {
  title: "Forms/RTextField",
  component: RTextField,
  argTypes: {
    variant: {
      control: "inline-radio",
      options: ["outlined", "filled", "underlined", "plain"],
    },
    density: {
      control: "inline-radio",
      options: ["default", "comfortable", "compact"],
    },
    prefixLabel: {
      control: "inline-radio",
      options: [undefined, "stacked", "inline"],
    },
    color: { control: "text" },
    errorMessages: { control: "text" },
  },
  render: (args) => ({
    components: { RTextField },
    setup: () => {
      const value = ref("");
      return { args, value };
    },
    template: `
      <div style="width: 360px">
        <RTextField v-model="value" v-bind="args" />
      </div>
    `,
  }),
};

export default meta;

type Story = StoryObj<typeof RTextField>;

// ── Defaults ────────────────────────────────────────────────────────

export const Default: Story = {
  args: { placeholder: "username" },
};

export const WithIcon: Story = {
  args: { placeholder: "Search ROMs", prependInnerIcon: "mdi-magnify" },
};

export const Password: Story = {
  args: {
    type: "password",
    placeholder: "••••••••",
    prependInnerIcon: "mdi-lock",
    appendInnerIcon: "mdi-eye",
  },
};

// ── Variants ────────────────────────────────────────────────────────

export const VariantLadder: Story = {
  name: "Variant ladder",
  render: () => ({
    components: { RTextField },
    setup: () => ({
      outlined: ref("outlined"),
      filled: ref("filled"),
      underlined: ref("underlined"),
      plain: ref("plain"),
    }),
    template: `
      <div style="display:flex;flex-direction:column;gap:16px;width:360px">
        <RTextField v-model="outlined" variant="outlined" placeholder="outlined (default)" prepend-inner-icon="mdi-account" />
        <RTextField v-model="filled" variant="filled" placeholder="filled" prepend-inner-icon="mdi-account" />
        <RTextField v-model="underlined" variant="underlined" placeholder="underlined" prepend-inner-icon="mdi-account" />
        <RTextField v-model="plain" variant="plain" placeholder="plain" prepend-inner-icon="mdi-account" />
      </div>
    `,
  }),
};

// ── Densities ──────────────────────────────────────────────────────

export const DensityLadder: Story = {
  name: "Density ladder",
  render: () => ({
    components: { RTextField },
    setup: () => ({
      a: ref(""),
      b: ref(""),
      c: ref(""),
    }),
    template: `
      <div style="display:flex;flex-direction:column;gap:14px;width:360px">
        <RTextField v-model="a" density="default" placeholder="default · 48px" prepend-inner-icon="mdi-account" />
        <RTextField v-model="b" density="comfortable" placeholder="comfortable · 40px (default)" prepend-inner-icon="mdi-account" />
        <RTextField v-model="c" density="compact" placeholder="compact · 32px" prepend-inner-icon="mdi-account" />
      </div>
    `,
  }),
};

// ── Labels ──────────────────────────────────────────────────────────

export const StackedLabel: Story = {
  name: "Label · stacked (forms)",
  args: {
    prefixLabel: "stacked",
    label: "Display name",
    placeholder: "Jane Doe",
    hint: "Shown next to your avatar in chats.",
  },
};

export const InlineLabel: Story = {
  name: "Label · inline (search bars)",
  args: {
    prefixLabel: "inline",
    label: "Search",
    placeholder: "Find a ROM…",
  },
};

export const WithSubtitle: Story = {
  name: "Subtitle · path under field",
  render: () => ({
    components: { RTextField },
    setup: () => ({
      filename: ref("Super Mario World (USA).sfc"),
    }),
    template: `
      <div style="width:420px">
        <RTextField
          v-model="filename"
          prefix-label="stacked"
          label="Filename"
        >
          <template #subtitle>
            <span style="font-size:13px;line-height:1">📁</span>
            /romm/library/snes/Super Mario World (USA).sfc
          </template>
        </RTextField>
      </div>
    `,
  }),
};

// ── States ──────────────────────────────────────────────────────────

export const WithHint: Story = {
  args: {
    label: "Email address",
    placeholder: "your@email.com",
    hint: "We'll only contact you about account events.",
    prependInnerIcon: "mdi-email",
  },
};

export const WithError: Story = {
  args: {
    label: "Email address",
    placeholder: "your@email.com",
    error: true,
    errorMessages: "Must be a valid email address",
    prependInnerIcon: "mdi-email",
  },
};

export const Validation: Story = {
  name: "Rules · live validation",
  render: () => ({
    components: { RTextField },
    setup: () => {
      const value = ref("");
      type FieldValue = string | number | null | undefined;
      const rules = [
        (v: FieldValue) =>
          !!v && String(v).length > 0 ? true : "Field is required",
        (v: FieldValue) =>
          String(v).length >= 3 ? true : "Must be at least 3 characters",
        (v: FieldValue) =>
          /^[a-z0-9_]+$/.test(String(v)) || !v
            ? true
            : "Lowercase letters, digits and underscore only",
      ];
      return { value, rules };
    },
    template: `
      <div style="width:360px;display:flex;flex-direction:column;gap:8px">
        <RTextField
          v-model="value"
          prefix-label="stacked"
          label="Username"
          placeholder="snake_case_only"
          :rules="rules"
        />
        <div style="font:11px sans-serif;color:var(--r-color-fg-muted)">
          Try blurring with an empty value, then typing.
        </div>
      </div>
    `,
  }),
};

export const Loading: Story = {
  args: {
    placeholder: "Searching…",
    loading: true,
    prependInnerIcon: "mdi-magnify",
  },
};

export const Disabled: Story = {
  args: {
    label: "Locked",
    prefixLabel: "stacked",
    placeholder: "Read-only",
    modelValue: "Disabled value",
    disabled: true,
  },
};

export const Readonly: Story = {
  args: {
    label: "Token",
    prefixLabel: "stacked",
    modelValue: "xxxxx-xxxxx-xxxxx",
    readonly: true,
    appendInnerIcon: "mdi-content-copy",
  },
  play: async ({ canvasElement }) => {
    const input = within(canvasElement).getByDisplayValue("xxxxx-xxxxx-xxxxx");
    await userEvent.type(input, "typed");
    await expect(input).toHaveValue("xxxxx-xxxxx-xxxxx");

    const field = canvasElement.querySelector<HTMLElement>(
      ".r-text-field__field",
    );
    await expect(field && getComputedStyle(field).borderStyle).toBe("dashed");
    // Focused by the click above, yet without the brand halo.
    await expect(field && getComputedStyle(field).boxShadow).toBe("none");
  },
};

// ── Clearable ──────────────────────────────────────────────────────

export const Clearable: Story = {
  render: () => ({
    components: { RTextField },
    setup: () => ({ value: ref("Type something then clear me") }),
    template: `
      <div style="width:360px">
        <RTextField
          v-model="value"
          prepend-inner-icon="mdi-pencil"
          clearable
          placeholder="Clearable input"
        />
      </div>
    `,
  }),
};

export const WithSuffix: Story = {
  render: () => ({
    components: { RTextField },
    setup: () => ({ value: ref("astral") }),
    template: `
      <div style="width:360px">
        <RTextField
          v-model="value"
          label="Search"
          prepend-inner-icon="mdi-magnify"
          suffix="16 of 627"
          clearable
        />
      </div>
    `,
  }),
};

// ── Color tones ────────────────────────────────────────────────────

export const ColorLadder: Story = {
  name: "Focus tone ladder",
  render: () => ({
    components: { RTextField },
    setup: () => ({
      primary: ref(""),
      success: ref(""),
      warning: ref(""),
      danger: ref(""),
      info: ref(""),
    }),
    template: `
      <div style="display:flex;flex-direction:column;gap:14px;width:360px">
        <RTextField v-model="primary" color="primary" placeholder="primary (default)" prefix-label="stacked" label="primary" />
        <RTextField v-model="success" color="success" placeholder="success" prefix-label="stacked" label="success" />
        <RTextField v-model="warning" color="warning" placeholder="warning" prefix-label="stacked" label="warning" />
        <RTextField v-model="danger" color="danger" placeholder="danger" prefix-label="stacked" label="danger" />
        <RTextField v-model="info" color="info" placeholder="info" prefix-label="stacked" label="info" />
      </div>
    `,
  }),
};

// ── Real-world ─────────────────────────────────────────────────────

export const LoginForm: Story = {
  name: "Login (underlined)",
  render: () => ({
    components: { RTextField, RButton },
    setup: () => ({
      user: ref(""),
      pass: ref(""),
      show: ref(false),
    }),
    template: `
      <div style="width:320px;display:flex;flex-direction:column;gap:16px;padding:24px;background:var(--r-color-bg-elevated);border:1px solid var(--r-color-border);border-radius:12px">
        <RTextField
          v-model="user"
          label="Username"
          variant="underlined"
          placeholder="username"
          prepend-inner-icon="mdi-account"
        />
        <RTextField
          v-model="pass"
          label="Password"
          variant="underlined"
          :type="show ? 'text' : 'password'"
          placeholder="password"
          prepend-inner-icon="mdi-lock"
          :append-inner-icon="show ? 'mdi-eye-off' : 'mdi-eye'"
          :append-inner-tooltip="show ? 'Hide password' : 'Show password'"
          @click:append-inner="show = !show"
        />
        <RButton block color="primary">Sign in</RButton>
      </div>
    `,
  }),
};

export const StackedForm: Story = {
  name: "Settings form (stacked)",
  render: () => ({
    components: { RTextField, RButton },
    setup: () => ({
      name: ref("Lucas Carter"),
      email: ref("lucas@romm.dev"),
      api: ref(""),
    }),
    template: `
      <div style="width:380px;display:flex;flex-direction:column;gap:14px;padding:20px;background:var(--r-color-bg-elevated);border:1px solid var(--r-color-border);border-radius:12px">
        <RTextField v-model="name" prefix-label="stacked" label="Display name" placeholder="How others see you" />
        <RTextField v-model="email" prefix-label="stacked" label="Email" placeholder="you@example.com" hint="Used for recovery only." />
        <RTextField v-model="api" prefix-label="stacked" label="API key" placeholder="Paste your API key" clearable />
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px">
          <RButton variant="text">Cancel</RButton>
          <RButton color="primary">Save changes</RButton>
        </div>
      </div>
    `,
  }),
};

export const InlineSearch: Story = {
  name: "Inline search bar",
  render: () => ({
    components: { RTextField },
    setup: () => ({ q: ref("") }),
    template: `
      <div style="width:480px">
        <RTextField
          v-model="q"
          prefix-label="inline"
          label="Filter"
          placeholder="Type to filter ROMs"
          clearable
        />
      </div>
    `,
  }),
};

// ── Multiline (`<textarea>`) ──────────────────────────────────

export const Multiline: Story = {
  name: "Multiline (textarea)",
  render: () => ({
    components: { RTextField },
    setup: () => ({ text: ref("") }),
    template: `
      <div style="width:480px">
        <RTextField
          v-model="text"
          label="Notes"
          prefix-label="stacked"
          placeholder="Write a longer note here…"
          multiline
          :rows="4"
        />
      </div>
    `,
  }),
};

export const MultilineMono: Story = {
  name: "Multiline (mono / JSON editor)",
  render: () => ({
    components: { RTextField },
    setup: () => ({
      text: ref(
        JSON.stringify(
          { name: "Mega Man X", platform: "snes", year: 1993 },
          null,
          2,
        ),
      ),
    }),
    template: `
      <div style="width:480px">
        <RTextField
          v-model="text"
          label="Raw payload"
          prefix-label="stacked"
          variant="outlined"
          multiline
          :rows="8"
          hide-details
          spellcheck="false"
          style="--mono: var(--r-font-family-mono)"
        />
      </div>
    `,
  }),
};
