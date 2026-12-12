import rule from "./no-redundant-mock-reset.js";
import { ruleTester } from "./testing";

const redundant = (name: string, option: string) => ({
  messageId: "redundant",
  data: { name, option },
});

ruleTester.run("no-redundant-mock-reset", rule, {
  valid: [
    "beforeEach(() => { vi.resetAllMocks(); });",
    "beforeAll(() => { vi.clearAllMocks(); });",
    "afterAll(vi.restoreAllMocks);",
    'it("unstubs mid-test", () => { vi.unstubAllGlobals(); });',
    "beforeEach(() => { setTimeout(() => vi.clearAllMocks()); });",
    "beforeEach(() => { other.clearAllMocks(); });",
    "afterEach(() => { vi.useRealTimers(); });",
  ],
  invalid: [
    {
      code: "beforeEach(() => { vi.clearAllMocks(); });",
      errors: [redundant("clearAllMocks", "clearMocks")],
    },
    {
      code: "afterEach(vi.restoreAllMocks);",
      errors: [redundant("restoreAllMocks", "restoreMocks")],
    },
    {
      code: "afterEach(function () { reset(); vi.unstubAllGlobals(); });",
      errors: [redundant("unstubAllGlobals", "unstubGlobals")],
    },
    {
      code: 'describe("x", () => { afterEach(() => vi.unstubAllEnvs()); });',
      errors: [redundant("unstubAllEnvs", "unstubEnvs")],
    },
  ],
});
