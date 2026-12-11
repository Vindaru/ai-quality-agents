/**
 * Locator registry: every element the suite touches, in one place.
 *
 * Rules (enforced by Medic's quality scan):
 *  - prefer role + accessible name (what a user and a screen reader see);
 *    fall back to data-testid only when there is no stable accessible name
 *  - never CSS classes, XPath or nth-child
 *  - one entry per line, so a heal is a one-line diff a reviewer can read
 *
 * Medic (the self-healing agent) patches entries here. It never edits specs.
 */
export type LocatorSpec =
  | { role: "button" | "link" | "heading" | "combobox" | "textbox" | "spinbutton" | "radio" | "table" | "status" | "alert"; name?: string; exact?: boolean }
  | { testId: string }
  | { label: string };

export const L = {
  login: {
    username: { label: "Username" },
    password: { label: "Password" },
    submit: { role: "button", name: "Sign in" },
    error: { role: "alert" },
  },
  home: {
    signIn: { role: "link", name: "Sign in" },
    signedInUser: { testId: "signed-in-user" },
    signOut: { role: "button", name: "Sign out" },
  },
  list: {
    memberHeading: { role: "heading", name: "My requests" },
    reviewerHeading: { role: "heading", name: "Review queue" },
    newRequest: { role: "link", name: "New request" },
    table: { role: "table" },
    error: { role: "alert" },
  },
  newRequest: {
    procedure: { label: "Procedure" },
    cost: { label: "Estimated cost (USD)" },
    routine: { role: "radio", name: "Routine" },
    urgent: { role: "radio", name: "Urgent" },
    note: { label: "Clinical note" },
    submit: { role: "button", name: "Submit request" },
    fieldError: { role: "alert" },
  },
  detail: {
    confirmation: { role: "status" },
    status: { testId: "request-status" },
    reason: { label: "Reason" },
    approve: { role: "button", name: "Approve" },
    deny: { role: "button", name: "Deny" },
    decisionError: { role: "alert" },
    generateSummary: { role: "button", name: "Generate summary" },
    summary: { testId: "summary-text" },
  },
} as const satisfies Record<string, Record<string, LocatorSpec>>;
