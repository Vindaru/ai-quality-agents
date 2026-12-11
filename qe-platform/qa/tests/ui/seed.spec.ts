import { expect, test } from "../../src/fixtures.ts";
import { STORAGE } from "../../src/env.ts";

// Seed for Playwright's interactive agents (planner / generator / healer, see
// .claude/agents/): it puts the browser in a known state (signed in as a
// member, on the home page) before an agent starts exploring. It also runs in
// the normal suite as a smoke test.
test.use({ storageState: STORAGE.member });

test("seed: signed-in member on the home page", { tag: ["@seed", "@ui", "@REQ-101"] }, async ({ page, pages }) => {
  await pages.list.open();
  await expect(page.getByRole("heading", { name: "My requests" })).toBeVisible();
});
