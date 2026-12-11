import { test as base, expect, type Page } from "@playwright/test";
import { CareflowApi } from "./api/client.ts";
import { OAuthClient } from "./auth/oauth.ts";
import { DataFactory } from "./data/factory.ts";
import { Db } from "./db/sql.ts";
import { warehouseFromEnv, type Warehouse } from "./db/warehouse.ts";
import { STORAGE } from "./env.ts";
import { LoginPage } from "./pages/LoginPage.ts";
import { NewRequestPage } from "./pages/NewRequestPage.ts";
import { RequestDetailPage } from "./pages/RequestDetailPage.ts";
import { RequestListPage } from "./pages/RequestListPage.ts";

interface Pages {
  login: LoginPage;
  list: RequestListPage;
  newRequest: NewRequestPage;
  detail: RequestDetailPage;
}

interface TestFixtures {
  /** Page objects bound to the default `page` (whatever storageState the project gives it). */
  pages: Pages;
  /** A browser page signed in as the member / reviewer, from the saved auth state. */
  memberPage: Page;
  reviewerPage: Page;
  data: DataFactory;
}

interface WorkerFixtures {
  oauth: OAuthClient;
  memberApi: CareflowApi;
  otherMemberApi: CareflowApi;
  reviewerApi: CareflowApi;
  anonApi: CareflowApi;
  db: Db;
  warehouse: Warehouse;
}

const pagesFor = (page: Page): Pages => ({
  login: new LoginPage(page),
  list: new RequestListPage(page),
  newRequest: new NewRequestPage(page),
  detail: new RequestDetailPage(page),
});

export const test = base.extend<TestFixtures, WorkerFixtures>({
  // Worker-scoped: tokens and connections are created once per worker, not per test.
  oauth: [async ({}, use) => {
    const client = await OAuthClient.create();
    await use(client);
    await client.dispose();
  }, { scope: "worker" }],
  memberApi: [async ({ oauth }, use) => {
    const api = await CareflowApi.withToken((await oauth.tokensFor("member")).access_token);
    await use(api);
    await api.dispose();
  }, { scope: "worker" }],
  otherMemberApi: [async ({ oauth }, use) => {
    const api = await CareflowApi.withToken((await oauth.tokensFor("otherMember")).access_token);
    await use(api);
    await api.dispose();
  }, { scope: "worker" }],
  reviewerApi: [async ({ oauth }, use) => {
    const api = await CareflowApi.withToken((await oauth.tokensFor("reviewer")).access_token);
    await use(api);
    await api.dispose();
  }, { scope: "worker" }],
  anonApi: [async ({}, use) => {
    const api = await CareflowApi.withToken(null);
    await use(api);
    await api.dispose();
  }, { scope: "worker" }],
  db: [async ({}, use) => {
    const db = new Db();
    await use(db);
    await db.close();
  }, { scope: "worker" }],
  warehouse: [async ({}, use) => {
    const wh = warehouseFromEnv();
    await use(wh);
    await wh.close();
  }, { scope: "worker" }],

  pages: async ({ page }, use) => use(pagesFor(page)),
  memberPage: async ({ browser }, use) => {
    const ctx = await browser.newContext({ storageState: STORAGE.member });
    await use(await ctx.newPage());
    await ctx.close();
  },
  reviewerPage: async ({ browser }, use) => {
    const ctx = await browser.newContext({ storageState: STORAGE.reviewer });
    await use(await ctx.newPage());
    await ctx.close();
  },
  data: async ({ memberApi, reviewerApi }, use) => use(new DataFactory(memberApi, reviewerApi)),
});

export { expect, pagesFor };
