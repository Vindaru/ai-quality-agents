import { expect, test } from "../../src/fixtures.ts";
import { STORAGE } from "../../src/env.ts";

test.use({ storageState: STORAGE.member });

test.describe("Mobile web", { tag: ["@ui", "@mobile", "@REQ-101"] }, () => {
  test("a member can submit a request on a phone-sized screen", async ({ page, pages }) => {
    await pages.list.open();
    await expect(page.getByRole("heading", { name: "My requests" })).toBeVisible();
    await pages.list.startNewRequest();
    await pages.newRequest.submit({ procedure: "Overnight sleep study", cost: 2400 });
    await pages.detail.expectConfirmation("submitted");
    // Nothing should overflow horizontally on a narrow viewport.
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
