import rule from "./lazy-loading-before-src.js";
import { ruleTester, sfcTemplate } from "./testing";

const order = { messageId: "order" };

ruleTester.run("lazy-loading-before-src", rule, {
  valid: [
    sfcTemplate('<img loading="lazy" :src="url" />'),
    sfcTemplate('<img v-if="url" loading="lazy" src="/a.png" alt="" />'),
    sfcTemplate('<img :loading="mode" :src="url" :srcset="set" />'),
    sfcTemplate('<img :src="url" />'),
    sfcTemplate('<img v-bind="attrs" loading="lazy" />'),
    sfcTemplate('<RImg :src="url" loading="lazy" />'),
  ],
  invalid: [
    { ...sfcTemplate('<img :src="url" loading="lazy" />'), errors: [order] },
    { ...sfcTemplate('<img src="/a.png" loading="lazy" />'), errors: [order] },
    { ...sfcTemplate('<img :src="url" :loading="mode" />'), errors: [order] },
    {
      ...sfcTemplate('<img :srcset="set" loading="lazy" :src="url" />'),
      errors: [order],
    },
    { ...sfcTemplate('<iframe :src="url" loading="lazy" />'), errors: [order] },
  ],
});
