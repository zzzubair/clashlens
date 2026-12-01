import { expect, test, type Page } from "@playwright/test";

import { ensureAccount, signIn } from "./helpers/account";

const tabs = (page: Page) => page.locator("nav.tabbar");

test("on a phone the bottom bar opens each tab, and the footer keeps Blog, Discord and Privacy", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const bar = tabs(page);
  await expect(bar).toBeVisible();
  const header = page.getByRole("banner");
  await expect(header.getByRole("button", { name: "Switch to night sky" })).toBeVisible();
  await expect(header.getByRole("link", { name: "Sign in", exact: true })).toBeVisible();
  await expect(bar.getByRole("link")).toHaveText([
    "Home",
    "Rankings",
    "Armies",
    "Crews",
    "Watchlists",
  ]);
  for (const item of await bar.getByRole("link").all()) {
    const box = (await item.boundingBox())!;
    expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);

  await bar.getByRole("link", { name: "Rankings" }).click();
  await expect(page).toHaveURL(/\/leaderboards\/tracked/);
  await expect(bar.getByRole("link", { name: "Rankings" })).toHaveAttribute(
    "aria-current",
    "page",
  );

  // Blog, Discord and Privacy sit in the footer, clear of the bar.
  const footer = page.getByRole("contentinfo");
  await expect(footer.getByRole("link", { name: /^Discord/ })).toHaveAttribute(
    "target",
    "_blank",
  );
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  const top = (await bar.boundingBox())!.y;
  for (const name of ["Blog", /^Discord/, "Privacy"]) {
    const link = (await footer.getByRole("link", { name }).boundingBox())!;
    expect(link.y + link.height).toBeLessThanOrEqual(top);
  }
  await footer.getByRole("link", { name: "Blog" }).click();
  await expect(page).toHaveURL(/\/blog$/);
  await expect(bar.locator("[aria-current]")).toHaveCount(0);
});

// The old centred Home icon is gone: Home is the first word on the bar.
test("every tab fits on the bar at every phone width", async ({ page }) => {
  await page.goto("/");
  for (const width of [320, 360, 375, 390, 430]) {
    await page.setViewportSize({ width, height: 844 });
    for (const item of await tabs(page).getByRole("link").all()) {
      const box = (await item.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
      expect(
        await item.evaluate((el) => el.scrollWidth <= el.clientWidth),
        `${await item.textContent()} fits at ${width}px`,
      ).toBe(true);
    }
  }
});

// The bottom bar is for phones and an upright iPad; wider screens, touch or
// not, use the top bar.
test("an upright iPad uses the bottom bar; held sideways it uses the top bar", async ({
  browser,
  baseURL,
}) => {
  for (const [width, height, bottom] of [
    [820, 1180, true],
    [1180, 820, false],
  ] as const) {
    const tablet = await browser.newContext({
      baseURL,
      viewport: { width, height },
      hasTouch: true,
      isMobile: true,
    });
    const touch = await tablet.newPage();
    await touch.goto("/");
    await expect(tabs(touch)).toBeVisible({ visible: bottom });
    await expect(touch.locator("nav.bar-nav")).toBeVisible({ visible: !bottom });
    await tablet.close();
  }
});

test("a tapped tab is chosen at once and loads once, however often it is tapped", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/blog");
  const bar = tabs(page);
  const rankings = bar.getByRole("link", { name: "Rankings" });
  const line = page.locator(".loading-bar");
  await expect(bar.locator("[aria-current]")).toHaveCount(0);

  // Hold the page's data, as a slow server or phone signal would.
  let loads = 0;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(
    (url) => url.pathname === "/leaderboards/tracked.data",
    async (route) => {
      loads += 1;
      await held;
      await route.continue();
    },
  );
  await rankings.click();
  await expect(rankings).toHaveAttribute("aria-current", "page");
  await expect(line).toHaveCount(1);
  await rankings.click();
  await expect(page).toHaveURL(/\/blog$/);
  // Ctrl/Cmd and middle clicks are left to the browser, which opens the tab's
  // page in a new tab. Headless Chromium does not open one every time, so
  // this checks the page did not cancel the click.
  await page.evaluate(() => {
    const kept: boolean[] = [];
    Object.assign(window, { kept });
    for (const type of ["click", "auxclick"])
      window.addEventListener(type, (event) => kept.push(!event.defaultPrevented));
  });
  await rankings.click({ modifiers: ["ControlOrMeta"] });
  await rankings.click({ button: "middle" });
  expect(
    await page.evaluate(() => (window as unknown as { kept: boolean[] }).kept),
  ).toEqual([true, true]);
  await expect(page).toHaveURL(/\/blog$/);
  release();

  await expect(page).toHaveURL(/\/leaderboards\/tracked\?view=live&page=1$/);
  await expect(rankings).toHaveAttribute("aria-current", "page");
  await expect(line).toHaveCount(0);
  expect(loads).toBe(1);
});

test("tapping the open tab from a later page shows the page loading, also with reduced motion", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/leaderboards/tracked?view=live&page=2");
  const rankings = tabs(page).getByRole("link", { name: "Rankings" });
  await expect(rankings).toHaveAttribute("aria-current", "page");
  const line = page.locator(".loading-bar");
  await expect(line).toHaveCount(0);

  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(
    (url) => url.pathname === "/leaderboards/tracked.data",
    async (route) => {
      await held;
      await route.continue();
    },
  );
  await rankings.click();
  await expect(line).toHaveCount(1);
  await expect(line).toBeVisible();
  release();
  await expect(page).toHaveURL(/view=live&page=1$/);
  await expect(line).toHaveCount(0);
});

test("signed in on a phone, every bottom tab keeps the account in the top bar", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  // Its own identity with no linked player, so no other test's player changes
  // what the dashboard shows.
  await page.route("**/authorize?*", async (route) => {
    const url = new URL(route.request().url());
    url.searchParams.set("login_hint", "fixture-google-subject-3501");
    await route.continue({ url: url.href });
  });
  await signIn(page);
  await ensureAccount(page, "lenstabs", "Lens Tabs");
  await page.goto("/");
  const header = page.getByRole("banner");
  const account = header.locator("details.pop > summary");
  await expect(account).toHaveAttribute("aria-label", "Account: Lens Tabs");
  const bar = tabs(page);
  const stillSignedIn = async (path: RegExp) => {
    await expect(page).toHaveURL(path);
    await expect(header.getByRole("link", { name: "Sign in", exact: true })).toHaveCount(
      0,
    );
    await expect(account).toHaveAttribute("aria-label", "Account: Lens Tabs");
    await expect(bar.getByRole("link").first()).toHaveText("Home");
  };
  for (const [tab, path] of [
    ["Rankings", /\/leaderboards\/tracked\?view=live/],
    ["Armies", /\/analytics\/armies$/],
    ["Home", /\/$/],
    ["Crews", /\/crews$/],
    ["Watchlists", /\/account\/watchlists$/],
  ] as const) {
    await bar.getByRole("link", { name: tab }).click();
    await stillSignedIn(path);
  }
  await page.getByRole("contentinfo").getByRole("link", { name: "Blog" }).click();
  await stillSignedIn(/\/blog$/);
});

test("tapping a player shows the page loading until their page shows", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/leaderboards/tracked?view=live&page=1");
  const player = page.locator('main a[href^="/players/"]').first();
  const line = page.locator(".loading-bar");
  await expect(line).toHaveCount(0);

  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(
    (url) => url.pathname.startsWith("/players/") && url.pathname.endsWith(".data"),
    async (route) => {
      await held;
      await route.continue();
    },
  );
  await player.click();
  await expect(line).toBeVisible();
  release();
  await expect(page).toHaveURL(/\/players\//);
  await expect(line).toHaveCount(0);
});

// The old "details*.css downloads before any tap" check is gone: each page now
// carries its own styles, and React Router loads them before showing the page.
