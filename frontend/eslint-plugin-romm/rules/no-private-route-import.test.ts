import rule from "./no-private-route-import.js";
import { ruleTester } from "./testing";

const at = (path: string) => `/repo/frontend/src/${path}`;
const closed = (folder: string) => [{ messageId: "closed", data: { folder } }];

ruleTester.run("no-private-route-import", rule, {
  valid: [
    {
      filename: at("app/_home/Home.page.vue.ts"),
      code: 'import { a } from "@/app/_home/widgets/a";',
    },
    {
      filename: at("app/_rom/_ejs/Player.ts"),
      code: 'import { a } from "../exit";',
    },
    {
      filename: at("app/_home/Home.ts"),
      code: 'import { a } from "@/app/utils/a";',
    },
    {
      filename: at("app/stores/a.ts"),
      code: 'import { A } from "@/__generated__/models/A";',
    },
    { filename: at("app/stores/a.ts"), code: 'import _ from "_lodash/_a";' },
  ],
  invalid: [
    {
      filename: at("app/_scan/Scan.ts"),
      code: 'import { a } from "@/app/_home/a";',
      errors: closed("app/_home"),
    },
    {
      filename: at("app/_rom/Game.ts"),
      code: 'import { a } from "./_ejs/a";',
      errors: closed("app/_rom/_ejs"),
    },
    {
      filename: at("app/utils/a.ts"),
      code: 'export { a } from "../_home/a";',
      errors: closed("app/_home"),
    },
    {
      filename: at("app/shell/Nav.ts"),
      code: 'const a = () => import("@/app/_home/Home.page.vue");',
      errors: closed("app/_home"),
    },
  ],
});
