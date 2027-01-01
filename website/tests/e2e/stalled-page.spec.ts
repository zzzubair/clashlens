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

  const dropped = page.waitForEvent("requestfailed", (request) =>
    isPlayerRead(new URL(request.url())),
  );
  await button(page).dblclick();
  await dropped;
  await expect(button(page)).toHaveText("Trying again…");
  await expect.poll(() => reads.length).toBe(2);
  await reads[1].continue();
  await expect(page).toHaveURL(/\/players\//);
  await expect(page.locator(".player-page")).toBeVisible();
  await expect(notice(page)).toHaveCount(0);
  expect(reads).toHaveLength(2);

  await page.unrouteAll();
  await page.goBack();
  await expect(page).toHaveURL(list);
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

test("a page whose code is lost leaves the old page up until Try again opens it", async ({
  page,
  context,
}) => {
  await openOnPhone(page);
  const list = page.url();
  let loads = 0;
  page.on("domcontentloaded", () => (loads += 1));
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
  expect(loads).toBe(0);

  await page.unrouteAll();
  await context.setOffline(false);
  await button(page).click();
  await expect(page).toHaveURL(/\/players\//);
  await expect(page.locator(".player-page")).toBeVisible();
  await expect(notice(page)).toHaveCount(0);
  await page.goBack();
  await expect(page).toHaveURL(list);
});

test("losing the connection while Try again shows keeps the page", async ({ page }) => {
  await openOnPhone(page);
  const reads = await hold(page, isPlayerRead);
  await playerLink(page).click();
  await expect.poll(() => reads.length).toBe(1);
  await passDeadline(page);
  await reads[0].abort("internetdisconnected");
  await button(page).click();
  await expect.poll(() => reads.length).toBe(2);
  await reads[1].abort("internetdisconnected");
  await expect(button(page)).toHaveText("Try again");
  await expect(playerLink(page)).toBeVisible();
  await expect(page.getByText("The page could not be loaded")).toHaveCount(0);
  await button(page).click();
  await expect.poll(() => reads.length).toBe(3);
  await reads[2].continue();
  await expect(page.locator(".player-page")).toBeVisible();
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

test("Try again keeps the place on a page whose links keep it", async ({ page }) => {
  await openOnPhone(page, "/analytics/armies?category=troops");
  const types = page.getByRole("navigation", { name: "Unit type" });
  const other = types.locator("a:not([aria-current])").first();
  const filters = page.getByRole("form", { name: "Army analytics filters" });
  await filters.evaluate((el) =>
    window.scrollTo(0, el.getBoundingClientRect().top - 150),
  );
  const place = await page.evaluate(() => window.scrollY);
  expect(place).toBeGreaterThan(0);
  const entries = await page.evaluate(() => history.length);
  const address = new URL((await other.getAttribute("href"))!, page.url()).href;

  const reads = await hold(page, (url) => url.pathname === "/analytics/armies.data");
  await other.click();
  await expect.poll(() => reads.length).toBe(1);
  await passDeadline(page);
  await button(page).click();
  await expect.poll(() => reads.length).toBe(2);
  await reads[1].continue();
  await expect(page).toHaveURL(address);
  const placeAfter = await page.evaluate(() => window.scrollY);
  expect(Math.abs(placeAfter - place)).toBeLessThanOrEqual(2);
  expect(await page.evaluate(() => history.length)).toBe(entries);
});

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
