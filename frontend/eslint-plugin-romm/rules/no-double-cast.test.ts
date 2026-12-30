import { RuleTester } from "eslint";
import tseslint from "typescript-eslint";
import rule from "./no-double-cast.js";

const ruleTester = new RuleTester({
  languageOptions: { parser: tseslint.parser },
});

const errors = [{ messageId: "doubleCast" }];

ruleTester.run("no-double-cast", rule, {
  valid: [
    "const a = b as unknown;",
    "const a = b as string;",
    "const a = b as const;",
    "const mock = vi.fn<Check>();",
  ],
  invalid: [
    { code: "const a = b as unknown as string;", errors },
    { code: "call(...([a, b] as unknown as []));", errors },
    { code: "(vm as unknown as Vm).open();", errors },
    { code: "const a = <string>(<unknown>b);", errors },
  ],
});
