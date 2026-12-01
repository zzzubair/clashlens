import type { FrontPageData } from "../../app/lib/dashboard-data";
import { decodePageData, encodePageData } from "./helpers/player-page";
import { expect, test, type Locator, type Page } from "@playwright/test";

const homeSearch = (page: Page) =>
  page.getByRole("searchbox", { name: "Search players and Clash Lens profiles" });
const homeSuggestions = (page: Page) =>
  page.getByRole("region", { name: "Player and profile search suggestions" });
const findButton = (page: Page) =>
  page.getByRole("main").getByRole("button", { name: "Find", exact: true });
const searchDialog = (page: Page) => page.getByRole("dialog", { name: "Find a player" });
const headerFind = (page: Page) =>
  page.getByRole("banner").getByRole("button", { name: "Find a player" });

// Retries until the page's scripts are running and the header search input has focus.
async function openHeaderSearch(page: Page, open: () => Promise<void>) {
  const input = searchDialog(page).getByRole("searchbox", {
    name: "Name, player tag or Clash Lens user",
  });
  await expect(async () => {
    if (!(await input.isVisible())) await open();
    await expect(input).toBeFocused({ timeout: 1_000 });
  }).toPass();
  return input;
}

test("fan content notice is exact, linked and readable on phones in both themes", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 812 });
  await page.goto("/");
  const footer = page.getByRole("contentinfo");
  await expect(footer.getByRole("link", { name: "Blog" })).toHaveAttribute(
    "href",
    "/blog",
  );
  await expect(footer.locator(".foot-legal")).toHaveText(
    "This material is unofficial and is not endorsed by Supercell. For more information see Supercell's Fan Content Policy: www.supercell.com/fan-content-policy.",
  );
  await expect(
    footer.getByRole("link", { name: "www.supercell.com/fan-content-policy" }),
  ).toHaveAttribute("href", "https://www.supercell.com/fan-content-policy");
  for (const theme of ["light", "dark"]) {
    // Save the choice like the theme toggle does; the page resets an unsaved theme.
    await page.evaluate((value) => localStorage.setItem("clashlens-theme", value), theme);
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await footer.scrollIntoViewIfNeeded();
    await expect(footer).toBeVisible();
    const bounds = await footer.boundingBox();
    expect(bounds).not.toBeNull();
    expect(bounds!.x).toBeGreaterThanOrEqual(0);
    expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(320);
    expect(await footer.evaluate((element) => element.scrollWidth)).toBeLessThanOrEqual(
      bounds!.width,
    );
    expect(
      await footer.evaluate((element) => parseFloat(getComputedStyle(element).fontSize)),
    ).toBeGreaterThanOrEqual(12);
  }
});

test("old About links open home", async ({ page }) => {
  const response = await page.request.get("/about", { maxRedirects: 0 });
  expect(response.status()).toBe(301);
  expect(response.headers()["location"]).toBe("/");

  await page.goto("/about");
  await expect(page).toHaveURL(/\/$/);
  await expect(
    page.getByRole("heading", { name: "Legend League, live.", level: 1 }),
  ).toBeVisible();
});

test("the front page and the full leaderboard show collected synthetic players", async ({
  page,
}) => {
  await page.goto("/");

  await expect(
    page.getByRole("heading", { name: "Legend League, live.", level: 1 }),
  ).toBeVisible();
  const preview = page.getByRole("region", { name: "Your day, as it happens" });
  await expect(preview.getByRole("link", { name: "Create account" })).toHaveAttribute(
    "href",
    "/signup",
  );
  await expect(preview.getByRole("link", { name: "Sign in" })).toHaveAttribute(
    "href",
    "/login",
  );
  await expect(
    page.getByRole("banner").getByRole("link", { name: "Sign in", exact: true }),
  ).toHaveAttribute("href", "/login?returnPath=%2F");
  await expect(
    page.getByRole("heading", { name: /^(Top 10 now|Close behind)$/ }),
  ).toBeVisible();
  await expect(homeSearch(page)).toBeVisible();
  // The top three stand on the podium; the ranking rows hold the rest.
  await expect(
    page.getByRole("region", { name: /^(Top 10 now|Close behind)$/ }).getByRole("list"),
  ).toBeVisible();
  const synthetic = page
    .getByRole("main")
    .getByRole("link", { name: /Synthetic Clasher 001/ })
    .first();
  await expect(synthetic).toBeVisible();
  // Tags stay off the Top 10; the link still opens the saved player.
  await expect(synthetic).not.toContainText("#2PP");
  await expect(synthetic).toHaveAttribute("href", /\/players\/%232PP$/);

  await page.getByRole("link", { name: "All rankings" }).click();
  await expect(page).toHaveURL(/\/leaderboards\/tracked\?view=live&page=1$/);
  await expect(page.getByRole("heading", { name: "Rankings", level: 1 })).toBeVisible();
  await expect(
    page.getByRole("table", { name: /^Live rankings, places / }),
  ).toBeVisible();
});

test("player search uses saved backend data", async ({ page }) => {
  await page.goto("/?q=Synthetic%20Clasher%20001");

  await expect(page).toHaveURL(/\/search\?q=Synthetic(?:\+|%20)Clasher(?:\+|%20)001$/);
  await expect(
    page.getByRole("heading", { name: "Find a player", level: 1 }),
  ).toBeVisible();
  await expect(page.getByRole("heading", { name: /^\d+ players?$/ })).toBeVisible();
  await expect(page.getByText("Synthetic Clasher 001").first()).toBeVisible();
  await expect(page.locator(".sr-body").getByText(/#2PP/).first()).toBeVisible();
});

test("leaderboard updates stay visible and expandable on a 375 px phone", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  // The board shows one update time; a row shows its own only when it fell
  // over 10 minutes behind the board's newest. Move two rows 20 minutes back.
  const saved = await page.request.get("/leaderboards/tracked.data?view=live&page=1");
  const data = decodePageData<Record<string, { data?: FrontPageData }>>(
    await saved.text(),
  );
  const board = Object.values(data).find((route) => route.data?.leaderboard)?.data
    ?.leaderboard;
  const newest =
    board?.sourceObservations?.newestObservedAt ?? board?.provenance.observedAt;
  expect(newest, "saved board has a newest reading").toBeTruthy();
  expect(board!.entries.length, "enough rows to move two back").toBeGreaterThan(4);
  for (const index of [1, 3])
    board!.entries[index]!.freshness.observedAt = new Date(
      Date.parse(newest!) - 20 * 60_000,
    ).toISOString();
  const body = encodePageData(data);
  await page.route("**/leaderboards/tracked.data*", (route) =>
    route.fulfill({ contentType: saved.headers()["content-type"], body }),
  );
  await page.goto("/blog");
  await page.evaluate(() => {
    history.pushState(null, "", "/leaderboards/tracked?view=live&page=1");
    dispatchEvent(new PopStateEvent("popstate"));
  });
  const updated = page.locator(".rk-meta .rk-updated");
  await expect(updated).toBeVisible();
  await expect(updated).toContainText(/updated (.+ ago|just now)/);
  await expect(updated.locator("time")).toHaveAttribute("datetime", /.+/);
  await expect(updated.locator("time")).toHaveAttribute("title", /UTC$/);
  const table = page.getByRole("table", { name: /^Live rankings, places / });
  const rows = table.locator("tbody tr");
  expect(await rows.count()).toBeGreaterThan(0);
  // Every row's update is read out; each row behind shows it.
  for (const row of await rows.all())
    await expect(row.locator("td.c-tr")).toContainText(/updated/i);
  const behind = rows.filter({ has: page.locator("details.rk-age") });
  await expect(behind).toHaveCount(2);
  for (const row of await behind.all())
    await expect(row.locator("details.rk-age > summary")).toBeVisible();
  const update = behind.first().locator("details.rk-age");
  await update.locator("summary").click();
  await expect(update.locator("time")).toBeVisible();
  await expect(update.locator("time")).toHaveAttribute("datetime", /.+/);
  await expect(update.locator("time")).toHaveAttribute("title", /UTC$/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(375);
  expect(await table.evaluate((element) => element.scrollWidth)).toBeLessThanOrEqual(375);
});

test("leaderboard ages and old-data labels advance while the page stays open", async ({
  page,
}) => {
  // The stack keeps collecting, and the clock change below makes the page read
  // the board again, so every read answers with this one saved board.
  const saved = await page.request.get("/leaderboards/tracked.data?view=live&page=1");
  expect(saved.ok()).toBe(true);
  const body = await saved.text();
  await page.route("**/leaderboards/tracked.data*", (route) =>
    route.fulfill({ contentType: saved.headers()["content-type"], body }),
  );
  await page.goto("/blog");
  await page.clock.install({ time: Date.now() + 60 * 60_000 });
  // Enter through client navigation so the page shows the saved board.
  await page.evaluate(() => {
    history.pushState(null, "", "/leaderboards/tracked?view=live&page=1");
    dispatchEvent(new PopStateEvent("popstate"));
  });
  // The board's one update time advances; its live dot shows only while
  // that update is at most 10 minutes old. Each row's own age, read out,
  // advances too.
  const updated = page.locator(".rk-meta .rk-updated");
  const pulse = updated.locator(".rk-pip");
  const update = page
    .getByRole("table", { name: /^Live rankings, places / })
    .locator("tbody tr td.c-tr")
    .first();
  await expect(updated).toContainText("1 h ago");
  await expect(pulse).toHaveCount(0);
  await expect(update).toContainText("1 h ago");
  const observedAt = Date.parse(
    (await updated.locator("time").getAttribute("datetime")) ?? "",
  );
  await page.clock.setSystemTime(observedAt + 2 * 60_000);
  await page.clock.runFor(30_000);
  await expect(updated).toContainText("2 min ago");
  await expect(pulse).toHaveCount(1);
  await page.clock.runFor(9 * 60_000);
  await expect(updated).toContainText("11 min ago");
  await expect(pulse).toHaveCount(0);
  await expect(update).not.toContainText(" h ago");
  await expect(update).toContainText(/\d+ min ago/);
});

test("an out-of-range leaderboard page offers a working link to page one", async ({
  page,
}) => {
  const response = await page.goto("/leaderboards/tracked?view=live&page=999999");
  expect(response?.status()).toBe(404);
  await expect(page.getByText("This page is past the end of the board.")).toBeVisible();
  await page.getByRole("link", { name: "Go to the top" }).click();
  await expect(page).toHaveURL(/view=live&page=1$/);
  await expect(
    page.getByRole("table", { name: /^Live rankings, places / }),
  ).toBeVisible();
});

test("search navigates without rebuilding the document and opens a matching player", async ({
  page,
}) => {
  await page.goto("/");
  await page.evaluate(() => {
    (
      window as Window & { clashLensNavigationMarker?: boolean }
    ).clashLensNavigationMarker = true;
  });

  await homeSearch(page).fill("Synthetic Clasher 001");
  await findButton(page).click();
  await expect(page).toHaveURL(/\/search\?q=Synthetic(?:\+|%20)Clasher(?:\+|%20)001$/);
  await expect(
    page.getByRole("heading", { name: "Find a player", level: 1 }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () =>
        (window as Window & { clashLensNavigationMarker?: boolean })
          .clashLensNavigationMarker,
    ),
  ).toBe(true);

  await page
    .locator(".sr-body")
    .getByRole("link", { name: /Synthetic Clasher 001/ })
    .first()
    .click();
  await expect(page).toHaveURL(/\/players\/%232PP$/);
  await expect(
    page.getByRole("heading", { name: "Synthetic Clasher 001" }),
  ).toBeVisible();
});

test.describe("on a touch phone", () => {
  test.use({ hasTouch: true, isMobile: true });

  // A finger on the middle of the element, whatever is drawn on top of it.
  async function tapMiddle(page: Page, element: Locator) {
    await element.evaluate((node) => node.scrollIntoView({ block: "center" }));
    const box = (await element.boundingBox())!;
    await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
  }

  for (const viewport of [
    { width: 390, height: 844 },
    { width: 844, height: 390 },
  ]) {
    test(`tapping home Find searches and players open their own page at ${viewport.width}x${viewport.height}`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      await page.goto("/");
      await homeSearch(page).fill("Synthetic Clasher 001");
      await expect(homeSuggestions(page)).toContainText("Synthetic Clasher 001");
      await tapMiddle(page, findButton(page));
      await expect(page).toHaveURL(
        /\/search\?q=Synthetic(?:\+|%20)Clasher(?:\+|%20)001$/,
      );
      await expect(
        page.getByRole("heading", { name: "Find a player", level: 1 }),
      ).toBeVisible();

      await page.goto("/");
      const top = page.getByRole("region", { name: /^(Top 10 now|Close behind)$/ });
      const row = top.locator(".rungs a").first();
      const rowPlayer = await row.getAttribute("href");
      await tapMiddle(page, row.locator(".rung-tr"));
      await expect(page).toHaveURL(new RegExp(`${rowPlayer}$`));
    });
  }
});

test("new search does not show suggestions from the previous query", async ({ page }) => {
  let releaseNewSearch = () => {};
  const delayedSearch = new Promise<void>((resolve) => {
    releaseNewSearch = resolve;
  });
  await page.route("**/resources/players/search*", async (route) => {
    if (new URL(route.request().url()).searchParams.get("q") === "Nobody Named This") {
      await delayedSearch;
    }
    await route.continue();
  });

  try {
    await page.goto("/");
    const input = homeSearch(page);
    await input.fill("Synthetic Clasher 001");
    await expect(homeSuggestions(page)).toContainText("Synthetic Clasher 001");

    const newRequest = page.waitForRequest((request) => {
      const url = new URL(request.url());
      return (
        url.pathname.startsWith("/resources/players/search") &&
        url.searchParams.get("q") === "Nobody Named This"
      );
    });
    await input.fill("Nobody Named This");
    await newRequest;
    await expect(homeSuggestions(page)).not.toContainText("Synthetic Clasher 001");
  } finally {
    releaseNewSearch();
  }
});

test("a proxy's JSON error keeps the search page and typed text, and Try again recovers", async ({
  page,
}) => {
  let failing = true;
  await page.route("**/resources/players/search*", (route) =>
    failing
      ? route.fulfill({ status: 502, json: { error: "upstream unavailable" } })
      : route.continue(),
  );
  await page.goto("/search");
  const input = homeSearch(page);
  const suggestions = homeSuggestions(page);
  await input.fill("Synthetic");
  await expect(suggestions).toContainText("Search unavailable.");
  await expect(
    page.getByRole("heading", { name: "Find a player", level: 1 }),
  ).toBeVisible();
  await expect(input).toHaveValue("Synthetic");

  failing = false;
  await suggestions.getByRole("button", { name: "Try again" }).click();
  await expect(suggestions).toContainText("Synthetic Clasher 001");
  await expect(suggestions).not.toContainText("Search unavailable.");
  await expect(input).toHaveValue("Synthetic");
});

test("search typed before the page's scripts start still shows suggestions", async ({
  page,
}) => {
  let releaseScripts!: () => void;
  const scriptsReleased = new Promise<void>((resolve) => {
    releaseScripts = resolve;
  });
  await page.route("**/assets/*.js", async (route) => {
    await scriptsReleased;
    await route.continue();
  });
  try {
    await page.goto("/", { waitUntil: "commit" });
    await homeSearch(page).fill("Synthetic Clasher 001");
    releaseScripts();
    await expect(homeSuggestions(page)).toContainText("Synthetic Clasher 001");
  } finally {
    releaseScripts();
  }
});

test("public pages render without browser JavaScript", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();

  const response = await page.goto("/");
  expect(response?.status()).toBe(200);
  await expect(
    page.getByRole("region", { name: /^(Top 10 now|Close behind)$/ }).getByRole("list"),
  ).toBeVisible();
  await homeSearch(page).fill("Synthetic Clasher 001");
  await findButton(page).click();
  await expect(page).toHaveURL(/\?q=Synthetic(?:\+|%20)Clasher(?:\+|%20)001$/);
  await expect(
    page.getByRole("heading", { name: "Find a player", level: 1 }),
  ).toBeVisible();

  await context.close();
});

test("header search opens from its button or / away from the search page, suggests players and closes on Escape", async ({
  page,
}) => {
  const searches: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/resources/players/search")) searches.push(request.url());
  });
  // The Search page's own field is the search there.
  await page.goto("/search");
  await expect(headerFind(page)).toHaveCount(0);

  await page.goto("/blog");
  const dialog = searchDialog(page);
  await expect(dialog).toBeHidden();
  const input = await openHeaderSearch(page, () => headerFind(page).click());
  expect(searches).toEqual([]);

  await input.fill("Synthetic Clasher 001");
  await expect(dialog.getByRole("listbox", { name: "Matches" })).toContainText(
    "Synthetic Clasher 001",
  );
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(headerFind(page)).toBeFocused();

  // "/" opens it too, and with Ctrl, Cmd or Alt held it does not.
  for (const modifier of ["Control", "Meta", "Alt"]) {
    await page.keyboard.press(`${modifier}+/`);
    await expect(dialog).toBeHidden();
  }
  await page.keyboard.press("/");
  await expect(input).toBeFocused();
  // Each opening starts empty.
  await expect(input).toHaveValue("");
});

test("typing / in another field does not open the header search", async ({ page }) => {
  await page.goto("/leaderboards/tracked?view=live&page=1");
  // Prove the shortcut is live on this page before typing elsewhere.
  await openHeaderSearch(page, () => page.keyboard.press("/"));
  await page.keyboard.press("Escape");
  await expect(searchDialog(page)).toBeHidden();
  const rankSearch = page.getByRole("searchbox", {
    name: "Find a name, tag or rank on the board",
  });
  await rankSearch.pressSequentially("a/b");
  await expect(rankSearch).toHaveValue("a/b");
  await expect(searchDialog(page)).toBeHidden();
});

test("header search is a full-width sheet on phones and jumps to an exact tag", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/players/%232PP");
  const heading = page.getByRole("heading", { name: "Synthetic Clasher 001" });
  await expect(heading).toBeVisible();
  const headingBefore = await heading.boundingBox();
  await openHeaderSearch(page, () => headerFind(page).click());
  const panel = page.locator("dialog.search-sheet");
  // Measure the sheet at rest, after it has grown open.
  await panel.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished)));
  const bounds = await panel.boundingBox();
  expect(bounds?.x).toBe(0);
  expect(bounds?.width).toBe(375);
  expect(await heading.boundingBox()).toEqual(headingBefore);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBe(true);

  await page.goto("/blog");
  const input = await openHeaderSearch(page, () => headerFind(page).click());
  await input.fill("#2pp");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/players\/%232PP$/);
  await expect(panel).toBeHidden();
});

test("pressing Enter on a name in the header search opens the full results", async ({
  page,
}) => {
  await page.goto("/blog");
  const input = await openHeaderSearch(page, () => headerFind(page).click());
  await input.fill("Synthetic Clasher 001");
  // Even once matches show, Enter alone runs the full search.
  await expect(
    searchDialog(page).getByRole("option", { name: /Synthetic Clasher 001/ }),
  ).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/search\?q=Synthetic(?:\+|%20)Clasher(?:\+|%20)001$/);
  await expect(
    page.getByRole("heading", { name: "Find a player", level: 1 }),
  ).toBeVisible();
});

test("the error page header has the search and jumps to an exact tag", async ({
  page,
}) => {
  const response = await page.goto("/no-such-page");
  expect(response?.status()).toBe(404);
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  const input = await openHeaderSearch(page, () => headerFind(page).click());
  await input.fill("#2pp");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/players\/%232PP$/);
  await expect(
    page.getByRole("heading", { name: "Synthetic Clasher 001" }),
  ).toBeVisible();
});

test("arrow keys move through search suggestions and the Top 10", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  const input = homeSearch(page);
  await input.fill("Synthetic Clasher 00");
  // The first option is "Every result", what Enter opens until a match is picked.
  const everyResult = homeSuggestions(page).getByRole("option").first();
  const suggestions = homeSuggestions(page).locator('[role="option"]:not(.search-all)');
  await expect(suggestions.nth(1)).toBeVisible();
  // The field keeps focus; the arrow keys pick the active match.
  const active = async (index: number) => {
    const id = await suggestions.nth(index).getAttribute("id");
    await expect(input).toHaveAttribute("aria-activedescendant", id!);
    await expect(suggestions.nth(index)).toHaveAttribute("aria-selected", "true");
  };
  await input.press("ArrowDown");
  await active(0);
  await page.keyboard.press("ArrowDown");
  await active(1);
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("ArrowUp");
  await expect(input).toHaveAttribute(
    "aria-activedescendant",
    (await everyResult.getAttribute("id"))!,
  );
  await expect(everyResult).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("ArrowDown");
  await active(0);
  const href = await suggestions.first().getAttribute("href");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`${href}$`));

  const links = page
    .getByRole("region", { name: /^(Top 10 now|Close behind)$/ })
    .locator(".rungs a");
  // A fresh stack is ready once #2PP is saved, but its shared Live board copy
  // can rank nobody for up to 30 seconds more; reload until the Top 10 shows.
  await expect(async () => {
    await page.goto("/");
    await expect(links.nth(2)).toBeVisible({ timeout: 2_000 });
  }).toPass({ intervals: [3_000] });
  // Retries until the page's scripts are running and handle the arrow keys.
  await expect(async () => {
    await links.first().focus();
    await page.keyboard.press("ArrowDown");
    await expect(links.nth(1)).toBeFocused({ timeout: 1_000 });
  }).toPass();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("ArrowUp");
  await expect(links.nth(1)).toBeFocused();
  const rowHref = await links.nth(1).getAttribute("href");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`${rowHref}$`));
});

test("arrow keys reach the header search suggestions", async ({ page }) => {
  await page.goto("/blog");
  const input = await openHeaderSearch(page, () => headerFind(page).click());
  await input.fill("Synthetic Clasher 001");
  // The first match, after the "Every result" option.
  const suggestion = searchDialog(page)
    .locator('[role="option"]:not(.search-all)')
    .first();
  await expect(suggestion).toBeVisible();
  await page.keyboard.press("ArrowDown");
  // Focus stays in the field; the first match becomes the active one.
  await expect(input).toBeFocused();
  await expect(input).toHaveAttribute(
    "aria-activedescendant",
    (await suggestion.getAttribute("id"))!,
  );
  await expect(suggestion).toHaveAttribute("aria-selected", "true");
  const href = await suggestion.getAttribute("href");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`${href}$`));
});
