import rule from "./no-physical-direction.js";
import { ruleTester, sfc } from "./testing";

const prop = { messageId: "physicalProp" };
const value = { messageId: "physicalValue" };
const token = { messageId: "physicalToken" };
const dirSelector = { messageId: "dirSelector" };

ruleTester.run("no-physical-direction", rule, {
  valid: [
    sfc(".a { margin-inline-start: 4px; inset-inline-end: 0; }"),
    sfc(".a { text-align: start; float: inline-end; }"),
    sfc(".a { border-inline-start-color: var(--r-color-border); }"),
    sfc(".a { padding-inline-start: var(--r-safe-s); }"),
    sfc(".a { padding: var(--r-safe-t) var(--r-safe-r) 0 var(--r-safe-l); }"),
    sfc(".a {\n  /* physical: follows the stick axis */\n  left: 50%;\n}"),
    sfc(".a { text-align: center; }"),
    { code: "const style = { left: 0, marginLeft: 4 };" },
  ],
  invalid: [
    {
      ...sfc(".a { margin-left: 4px; }"),
      errors: [{ ...prop, line: 4, column: 6, endColumn: 17 }],
    },
    {
      ...sfc(".a { left: 0; right: 0; }"),
      errors: [prop, prop],
    },
    {
      ...sfc(".a { border-right: 1px solid; border-left-color: red; }"),
      errors: [prop, prop],
    },
    {
      ...sfc(".a { border-top-left-radius: 4px; }"),
      errors: [prop],
    },
    {
      ...sfc(".a { text-align: left; float: Right; }"),
      errors: [value, value],
    },
    {
      ...sfc(".a { padding-inline-start: var(--r-safe-l); }"),
      errors: [token],
    },
    {
      ...sfc(".a { inset-inline-end: calc(8px + var(--r-safe-r)); }"),
      errors: [token],
    },
    {
      ...sfc("/* physical: unrelated */\n.a { left: 0; }"),
      errors: [prop],
    },
    {
      ...sfc(".a:dir(rtl) { transform: scaleX(-1); }"),
      errors: [{ ...dirSelector, line: 4, column: 3 }],
    },
  ],
});
