import { expect, type Page } from "@playwright/test";
import { DEMO_PASSWORD } from "../env.ts";
import { L } from "../locators.ts";
import { by } from "./base.ts";

export class LoginPage {
  constructor(private readonly page: Page) {}

  /** Full OIDC round trip through the UI: home -> IdP login form -> callback -> home. */
  async signIn(username: string, password = DEMO_PASSWORD) {
    await this.page.goto("/");
    await by(this.page, L.home.signIn).click();
    await by(this.page, L.login.username).fill(username);
    await by(this.page, L.login.password).fill(password);
    await by(this.page, L.login.submit).click();
  }

  async expectSignedInAs(name: string) {
    await expect(by(this.page, L.home.signedInUser)).toHaveText(name);
  }

  async expectRejected() {
    await expect(by(this.page, L.login.error)).toContainText("Incorrect username or password");
  }
}
