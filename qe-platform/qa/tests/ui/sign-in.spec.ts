import { expect, test } from "../../src/fixtures.ts";

test.describe("Sign-in through the identity provider", { tag: ["@ui", "@REQ-103"] }, () => {
  test("a wrong password is rejected on the IdP page", async ({ pages }) => {
    await pages.login.signIn("alex.member", "wrong-password");
    await pages.login.expectRejected();
  });

  test("sign out clears the session", async ({ page, pages }) => {
    await pages.login.signIn("alex.member");
    await pages.login.expectSignedInAs("Alex Rivera");
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("link", { name: "Sign in" })).toBeVisible();
    expect((await page.request.get("/api/requests")).status()).toBe(401);
  });
});
