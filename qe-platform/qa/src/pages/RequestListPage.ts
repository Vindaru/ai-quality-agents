import { expect, type Page } from "@playwright/test";
import { L } from "../locators.ts";
import { by } from "./base.ts";

export class RequestListPage {
  constructor(private readonly page: Page) {}

  async open() {
    await this.page.goto("/");
  }

  async startNewRequest() {
    await by(this.page, L.list.newRequest).click();
  }

  row(number: string) {
    return by(this.page, L.list.table).getByRole("row").filter({ hasText: number });
  }

  async openRequest(number: string) {
    await this.page.getByRole("link", { name: number, exact: true }).click();
  }

  async expectError(text: string) {
    await expect(by(this.page, L.list.error)).toContainText(text);
  }
}
