import type { Locator, Page } from "@playwright/test";
import type { LocatorSpec } from "../locators.ts";

/** Resolve a registry entry to a Playwright locator. */
export function by(page: Page, spec: LocatorSpec): Locator {
  if ("testId" in spec) return page.getByTestId(spec.testId);
  if ("label" in spec) return page.getByLabel(spec.label, { exact: true });
  return spec.name === undefined
    ? page.getByRole(spec.role)
    : page.getByRole(spec.role, { name: spec.name, exact: spec.exact ?? true });
}
