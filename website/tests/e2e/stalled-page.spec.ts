import { expect, test, type Page, type Route } from "@playwright/test";

import { ensureAccount, signIn } from "./helpers/account";

const TRY_AGAIN_AFTER_MS = 12_000;
const RANKINGS = "/leaderboards/tracked?view=live&page=1";
const notice = (page: Page) => page.locator(".page-stalled");
const button = (page: Page) => notice(page).getByRole("button");
const playerLink = (page: Page) => page.locator('main a[href^="/players/"]').first();
const isPlayerRead = (url: URL) =>
  url.pathname.startsWith("/players/") && url.pathname.endsWith(".data");

async function openOnPhone(page: Page, path = RANKINGS) {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() =>
    Object.defineProperty(navigator, "connection", { value: { saveData: true } }),
  );
  await page.clock.install();
  await page.goto(path, { waitUntil: "networkidle" });
}

async function hold(page: Page, match: (url: URL) => boolean) {
  const held: Route[] = [];
  await page.route(match, (route) => void held.push(route));
  return held;
}

function countLoads(page: Page) {
  const loads: string[] = [];
  page.on("domcontentloaded", () => void loads.push(page.url()));
  return loads;
}

async function passDeadline(page: Page) {
  await expect(page.locator(".page-loading")).toHaveCount(1);
  await page.clock.fastForward(TRY_AGAIN_AFTER_MS);
}

test("a page that never answers can be tried again from the page still on screen", async ({
  page,
}) => {
  await openOnPhone(page);
  const list = page.url();
  const reads = await hold(page, isPlayerRead);
  await playerLink(page).click();
  await expect.poll(() => reads.length).toBe(1);
  await expect(page.locator(".page-loading")).toHaveCount(1);
  await page.clock.fastForward(TRY_AGAIN_AFTER_MS - 3_000);
  await expect(notice(page)).toHaveCount(0);
  await page.clock.fastForward(3_000);

  await expect(notice(page).getByRole("alert")).toHaveText("Page still loading");
  await expect(button(page)).toHaveText("Try again");
  await expect(page).toHaveURL(list);
  await expect(playerLink(page)).toBeVisible();
  expect(await notice(page).evaluate((el) => el.contains(document.activeElement))).toBe(
    false,
  );
  const card = (await notice(page).boundingBox())!;
  const press = (await button(page).boundingBox())!;
  const bar = (await page.locator("nav.bottom-tabs").boundingBox())!;
  expect(Math.min(press.width, press.height)).toBeGreaterThanOrEqual(44);
  expect(card.x).toBeGreaterThanOrEqual(0);
  expect(card.x + card.width).toBeLessThanOrEqual(390);
  expect(card.y + card.height).toBeLessThan(bar.y);

  await button(page).dblclick();
  await expect.poll(() => reads.length).toBe(2);
  await expect(button(page)).toHaveText("Trying again…");
  await reads[1].continue();
  await expect(page).toHaveURL(/\/players\//);
  await expect(page.locator(".player-page")).toBeVisible();
  await expect(notice(page)).toHaveCount(0);
  expect(reads).toHaveLength(2);

  await page.unrouteAll();
  await page.goBack();
  await expect(page).toHaveURL(list);
  await expect(playerLink(page)).toBeVisible();
});

test("a slow page that arrives after Try again shows opens normally", async ({
  page,
}) => {
  await openOnPhone(page);
  const reads = await hold(page, isPlayerRead);
  await playerLink(page).click();
  await expect.poll(() => reads.length).toBe(1);
  await passDeadline(page);
  await expect(button(page)).toBeVisible();
  await reads[0].continue();
  await expect(page.locator(".player-page")).toBeVisible();
  await expect(notice(page)).toHaveCount(0);
  expect(reads).toHaveLength(1);
});

for (const retry of ["Try again", "a later tap"]) {
  test(`a page whose code is lost leaves the old page up until ${retry} opens it`, async ({
    page,
    context,
  }) => {
    await openOnPhone(page);
    const list = page.url();
    const loads = countLoads(page);
    const code = await hold(page, (url) =>
      /^\/assets\/player-[^/]+\.js$/.test(url.pathname),
    );
    await playerLink(page).click();
    await expect.poll(() => code.length).toBeGreaterThan(0);
    await context.setOffline(true);
    for (const route of code) await route.abort("internetdisconnected");
    await passDeadline(page);
    await expect(button(page)).toHaveText("Try again");
    await expect(playerLink(page)).toBeVisible();

    await button(page).click();
    await expect(button(page)).toHaveText("Try again");
    await expect(playerLink(page)).toBeVisible();
    expect(loads).toHaveLength(0);

    await page.unrouteAll();
    await context.setOffline(false);
    if (retry === "Try again") await button(page).click();
    else {
      await page
        .locator("nav.bottom-tabs")
        .getByRole("link", { name: "Analytics" })
        .click();
      await expect(page.locator(".analytics-page")).toBeVisible();
      await page.goBack();
      await playerLink(page).click();
    }
    await expect(page).toHaveURL(/\/players\//);
    await expect(page.locator(".player-page")).toBeVisible();
    await expect(notice(page)).toHaveCount(0);
    await page.goBack();
    await expect(page).toHaveURL(list);
  });
}

test("Try again finishes a Back whose address has already changed", async ({ page }) => {
  await openOnPhone(page);
  const list = page.url();
  await playerLink(page).click();
  await expect(page.locator(".player-page")).toBeVisible();
  const entries = await page.evaluate(() => history.length);
  const reads = await hold(page, (url) => url.pathname === "/leaderboards/tracked.data");
  await page.evaluate(() => history.back());
  await expect.poll(() => reads.length).toBe(1);
  await passDeadline(page);
  await expect(page.locator(".player-page")).toBeVisible();
  await button(page).click();
  await expect.poll(() => reads.length).toBe(2);
  await reads[1].continue();
  await expect(playerLink(page)).toBeVisible();
  await expect(page).toHaveURL(list);
  expect(await page.evaluate(() => history.length)).toBe(entries);
});

test("another link or Back clears Try again", async ({ page }) => {
  await openOnPhone(page, "/blog");
  const tabs = page.locator("nav.bottom-tabs");
  await tabs.getByRole("link", { name: "Rankings" }).click();
  await expect(playerLink(page)).toBeVisible();
  const reads = await hold(page, isPlayerRead);
  for (const leave of [
    () => page.goBack(),
    () => tabs.getByRole("link", { name: "Analytics" }).click(),
  ]) {
    await playerLink(page).click();
    await expect.poll(() => reads.length).toBe(1);
    await passDeadline(page);
    await expect(button(page)).toBeVisible();
    await leave();
    await expect(notice(page)).toHaveCount(0);
    await expect(page).not.toHaveURL(/\/players\/|\/leaderboards\//);
    await page.clock.fastForward(TRY_AGAIN_AFTER_MS);
    await expect(notice(page)).toHaveCount(0);
    reads.length = 0;
    await tabs.getByRole("link", { name: "Rankings" }).click();
    await expect(playerLink(page)).toBeVisible();
  }
});

for (const leave of ["another link", "Back"]) {
  test(`a page opened by ${leave} is not reloaded when lost code is found`, async ({
    page,
  }) => {
    await openOnPhone(page, "/blog");
    const tabs = page.locator("nav.bottom-tabs");
    await tabs.getByRole("link", { name: "Rankings" }).click();
    await expect(playerLink(page)).toBeVisible();
    const loads = countLoads(page);
    const checks = await hold(page, (url) => url.pathname === "/healthz");
    await page.route(/\/assets\/player-[^/]+\.js$/, (route) => route.abort());
    await playerLink(page).click();
    await expect.poll(() => checks.length).toBe(1);
    if (leave === "Back") await page.goBack();
    else await tabs.getByRole("link", { name: "Analytics" }).click();
    await expect(page).toHaveURL(leave === "Back" ? /\/blog$/ : /\/analytics\//);
    await expect(page.locator(".page-loading")).toHaveCount(0);
    await checks[0].fulfill({ status: 200 });
    await page.waitForTimeout(1_000);
    expect(loads).toHaveLength(0);

    await page.unrouteAll();
    await tabs.getByRole("link", { name: "Rankings" }).click();
    await playerLink(page).click();
    await expect(page).toHaveURL(/\/players\//);
    await expect(page.locator(".player-page")).toBeVisible();
  });
}

for (const [lost, identity] of [
  ["after the form is sent", "7302"],
  ["by an earlier tap", "7303"],
]) {
  test(`signing out leaves the private page when Home's code is lost ${lost}`, async ({
    page,
  }) => {
    await signIn(page, identity);
    await ensureAccount(page, `stalled_sign_out_${identity}`, "Stalled Sign Out");
    await openOnPhone(page, "/account/settings");
    let sent = 0;
    page.on("request", (request) => {
      if (request.method() === "POST" && request.url().includes("/logout")) sent += 1;
    });
    const checks = await hold(page, (url) => url.pathname === "/healthz");
    await page.route(/\/assets\/dashboard-[^/]+\.js$/, (route) => route.abort());
    const tappedFirst = lost === "by an earlier tap";
    if (tappedFirst) {
      await page.locator("nav.bottom-tabs").getByRole("link", { name: "Home" }).click();
      await expect.poll(() => checks.length).toBe(1);
    }
    await page.locator(".account-menu > summary").click();
    const answered = page.waitForResponse((response) =>
      response.url().includes("/logout"),
    );
    await page.getByRole("button", { name: "Sign out" }).click();
    await answered;
    await page.waitForTimeout(300);
    for (const check of checks)
      await (tappedFirst ? check.fulfill({ status: 200 }) : check.abort()).catch(
        () => undefined,
      );
    await expect(page.locator(".needs-account")).toBeVisible();
    expect(sent).toBe(1);
  });
}

test("a sent form is never offered Try again or sent twice", async ({ page }) => {
  await signIn(page, "7301");
  await ensureAccount(page, "stalled_form", "Stalled Form");
  await openOnPhone(page, "/blog");
  let sent = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().includes("/logout")) sent += 1;
  });
  const reads = await hold(page, (url) => url.pathname === "/_.data");
  await page.locator(".account-menu > summary").click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect.poll(() => reads.length).toBe(1);
  await passDeadline(page);
  await page.waitForTimeout(300);
  await expect(notice(page)).toHaveCount(0);
  await reads[0].continue();
  await expect(page).toHaveURL(/\/(\?.*)?$/);
  expect(sent).toBe(1);
});

test("an old tab whose files are gone still reloads to the new version", async ({
  page,
}) => {
  await openOnPhone(page);
  await page.route(/\/assets\/player-[^/]+\.js$/, (route) =>
    route.fulfill({ status: 404, body: "Not found" }),
  );
  const reloaded = page.waitForEvent("domcontentloaded");
  await playerLink(page).click();
  await reloaded;
  await expect(playerLink(page)).toBeVisible();
});
