import { expect, type Page } from "@playwright/test";
import { L } from "../locators.ts";
import { by } from "./base.ts";

export interface RequestForm {
  procedure?: string; // visible option label, e.g. "MRI, lumbar spine"
  cost?: number;
  urgency?: "routine" | "urgent";
  note?: string;
}

export class NewRequestPage {
  constructor(private readonly page: Page) {}

  async open() {
    await this.page.goto("/requests/new");
    // The procedure list loads from the API: wait for real options, not a timeout.
    await expect(by(this.page, L.newRequest.procedure).locator("option")).not.toHaveCount(1);
  }

  async fill(form: RequestForm) {
    if (form.procedure) await by(this.page, L.newRequest.procedure).selectOption({ label: form.procedure });
    if (form.cost !== undefined) await by(this.page, L.newRequest.cost).fill(String(form.cost));
    if (form.urgency === "urgent") await by(this.page, L.newRequest.urgent).check();
    if (form.note !== undefined) await by(this.page, L.newRequest.note).fill(form.note);
  }

  async submit(form: RequestForm) {
    await this.fill(form);
    await by(this.page, L.newRequest.submit).click();
  }

  async expectFieldError(text: string) {
    await expect(by(this.page, L.newRequest.fieldError).filter({ hasText: text })).toBeVisible();
  }
}
