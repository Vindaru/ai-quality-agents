import { expect, test } from "../../src/fixtures.ts";
import { STORAGE } from "../../src/env.ts";

test.use({ storageState: STORAGE.member });

// Network interception: drive states the real backend cannot easily produce.
test.describe("Network-level behaviour", { tag: ["@ui", "@REQ-101"] }, () => {
  test("a 500 from the list API shows a friendly error, not a blank page", async ({ page, pages }) => {
    await page.route("**/api/requests?*", (route) => route.fulfill({ status: 500, contentType: "application/problem+json", body: JSON.stringify({ status: 500, title: "Internal error", detail: "boom" }) }));
    await pages.list.open();
    await pages.list.expectError("Something went wrong. Please try again.");
  });

  test("an empty list renders the empty state", async ({ page, pages }) => {
    await page.route("**/api/requests?*", (route) => route.fulfill({ json: { items: [], total: 0 } }));
    await pages.list.open();
    await expect(page.getByText("You have no requests yet.")).toBeVisible();
  });

  test("the form sends exactly the payload the API contract expects", async ({ page, pages }) => {
    await pages.newRequest.open();
    const sent = page.waitForRequest((r) => r.url().endsWith("/api/requests") && r.method() === "POST");
    await pages.newRequest.submit({ procedure: "Physical therapy, knee", cost: 800, urgency: "urgent", note: "Synthetic: post-surgery rehab plan." });
    expect((await sent).postDataJSON()).toEqual({ procedureCode: "PT-KNEE", estimatedCost: 800, urgency: "urgent", clinicalNote: "Synthetic: post-surgery rehab plan." });
    await pages.detail.expectStatus("submitted");
  });

  test("a network failure on submit keeps the user's input", async ({ page, pages }) => {
    await pages.newRequest.open();
    await page.route("**/api/requests", (route) => (route.request().method() === "POST" ? route.abort("connectionreset") : route.fallback()));
    await pages.newRequest.submit({ procedure: "CT scan, head", cost: 900 });
    await expect(page.getByRole("alert")).toContainText("Something went wrong");
    await expect(page.getByLabel("Estimated cost (USD)")).toHaveValue("900");
  });
});
