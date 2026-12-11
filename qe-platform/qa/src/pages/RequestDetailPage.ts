import { expect, type Page } from "@playwright/test";
import { L } from "../locators.ts";
import { by } from "./base.ts";

export class RequestDetailPage {
  constructor(private readonly page: Page) {}

  async open(id: string) {
    await this.page.goto(`/requests/${id}`);
  }

  async expectConfirmation(text: string) {
    await expect(by(this.page, L.detail.confirmation)).toContainText(text);
  }

  async expectStatus(status: string) {
    await expect(by(this.page, L.detail.status)).toHaveText(status);
  }

  async approve(reason = "") {
    if (reason) await by(this.page, L.detail.reason).fill(reason);
    await by(this.page, L.detail.approve).click();
  }

  async deny(reason: string) {
    await by(this.page, L.detail.reason).fill(reason);
    await by(this.page, L.detail.deny).click();
  }

  async expectDecisionError(text: string) {
    await expect(by(this.page, L.detail.decisionError)).toContainText(text);
  }

  async generateSummary() {
    await by(this.page, L.detail.generateSummary).click();
    // The last sentence of the summary is the status line: wait for it rather than for a fixed time.
    await expect(by(this.page, L.detail.summary)).toContainText(/Current status: \w+\./);
  }

  async expectSummaryContains(text: string) {
    await expect(by(this.page, L.detail.summary)).toContainText(text);
  }
}
