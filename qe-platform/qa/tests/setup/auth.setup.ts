import { test as setup } from "@playwright/test";
import { STORAGE, USERS, type Persona } from "../../src/env.ts";
import { LoginPage } from "../../src/pages/LoginPage.ts";

// Sign in once per persona through the real UI (SPA -> BFF -> IdP form -> callback)
// and save the session cookie. Every UI test then starts already signed in.
for (const persona of Object.keys(USERS) as Persona[]) {
  setup(`sign in as ${persona}`, async ({ page }) => {
    const login = new LoginPage(page);
    await login.signIn(USERS[persona].username);
    await login.expectSignedInAs(USERS[persona].name);
    await page.context().storageState({ path: STORAGE[persona] });
  });
}
