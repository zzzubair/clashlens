import { expect, test, type Locator, type Page } from "@playwright/test";

import { worstCasePlayers } from "../fixtures/worst-case-players";

const findBox = (page: Page) =>
  page.getByRole("searchbox", { name: "Find a name, tag or rank on the board" });
const findButton = (page: Page) =>
  page.locator(".rk-find").getByRole("button", { name: "Find", exact: true });
const hits = (page: Page) => page.locator(".rank-search-results a");
const rows = (page: Page) => page.locator(".rk-table tbody tr");
const selectedRow = (page: Page) => page.locator(".rk-table tr.is-focus");

test("name search opens the player in the board with neighbors at 375px", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/leaderboards/tracked?view=live&page=1");
  await findBox(page).fill("Synthetic Clasher 001");
  await findButton(page).click();
  const match = hits(page).filter({ hasText: "#2PP" });
  // A match reads "#<place> name tag trophies".
  const numbers = match.locator(".t-num");
  await expect(numbers.first()).toHaveText(/^#[\d,]+$/);
  await expect(numbers.last()).toHaveText(/^[\d,]+$/);
  const rank = Number((await numbers.first().innerText()).slice(1).replaceAll(",", ""));
  await testInfo.attach("name-search-375px", {
    body: await page.screenshot(),
    contentType: "image/png",
  });
  await match.click();
  const selected = selectedRow(page);
  await expect(selected).toContainText("#2PP");
  await expect(selected.locator(".rk-rank")).toHaveText(rank.toLocaleString("en-US"));
  await expect(selected).toBeFocused();
  await expect(selected).toBeInViewport();
  expect(await rows(page).count()).toBeGreaterThan(1);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBe(true);
  await testInfo.attach("selected-rank-375px", {
    body: await page.screenshot(),
    contentType: "image/png",
  });
  await page.reload();
  await expect(selected).toBeInViewport();
});

test("only hash tags jump directly; back restores search", async ({ page }) => {
  await page.goto("/leaderboards/tracked?view=live&page=1&q=2pp");
  await expect(page).not.toHaveURL(/player=/);
  await expect(hits(page).filter({ hasText: "#2PP" })).toBeVisible();
  for (const tag of ["#2pp", "#2PP"]) {
    await page.goto("/leaderboards/tracked?view=live&page=1");
    await findBox(page).fill(tag);
    await findButton(page).click();
    await expect(page).toHaveURL(/player=%232PP/);
    await expect(selectedRow(page)).toContainText("#2PP");
    await expect(page.locator(".rank-search-results")).toHaveCount(0);
  }
  await page.goto("/leaderboards/tracked?view=live&page=1&q=Synthetic");
  await hits(page).first().click();
  await expect(selectedRow(page)).toBeVisible();
  await page.goBack();
  await expect(findBox(page)).toHaveValue("Synthetic");
  await expect(hits(page).first()).toBeVisible();
});

test("empty searches explain that there is no match", async ({ page }) => {
  await page.goto("/leaderboards/tracked?view=live&page=1&q=NoSuchClasherForThisTest");
  await expect(page.getByText(/^Nobody on the board matches/)).toBeVisible();
  await expect(hits(page)).toHaveCount(0);
  await expect(rows(page).first()).toBeVisible();
});

test.describe("on a touch phone with worst-case players", () => {
  test.use({ hasTouch: true, isMobile: true });

  async function openBoard(page: Page, view: "live" | "daily") {
    await page.goto(`/leaderboards/tracked?view=${view}&page=1`);
    await expect(rows(page).first()).toBeVisible();
    // Show the longest real names, clans and ranks in the first rows.
    await page.evaluate((players) => {
      const rows = document.querySelectorAll(".rk-table tbody tr");
      players.forEach((player, index) => {
        const row = rows[index]!;
        row.querySelector(".rk-rank")!.textContent = player.rank.toLocaleString();
        row.querySelector(".who-name")!.textContent = player.name;
        row.querySelector(".who .t-tag")!.textContent = `${player.tag} · ${player.clan}`;
        row.querySelector(".rk-tr")!.textContent = player.trophies.toLocaleString();
      });
    }, worstCasePlayers);
  }

  // A finger on the middle of the element, whatever is drawn on top of it.
  async function tapMiddle(page: Page, element: Locator) {
    await element.evaluate((node) => node.scrollIntoView({ block: "center" }));
    const box = (await element.boundingBox())!;
    await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
  }

  for (const viewport of [
    { width: 320, height: 568 },
    { width: 844, height: 390 },
  ]) {
    test(`controls and rows keep their own taps at ${viewport.width}x${viewport.height}`, async ({
      page,
    }, testInfo) => {
      await page.setViewportSize(viewport);
      await openBoard(page, "live");
      const table = page.locator(".rk-table");
      await expect(table.locator("caption")).toHaveText(/^Live rankings, places /);
      expect(
        await page.evaluate(
          () =>
            document.documentElement.scrollWidth - document.documentElement.clientWidth,
        ),
      ).toBeLessThanOrEqual(0);
      // Trophies line up down the column.
      const trophyEdges = await page
        .locator(".rk-table .rk-tr")
        .evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().right));
      expect(trophyEdges.length).toBeGreaterThan(1);
      expect(new Set(trophyEdges).size).toBe(1);
      await expect(
        page
          .locator(".rk-rank")
          .filter({ hasText: worstCasePlayers[5]!.rank.toLocaleString() }),
      ).toBeVisible();
      await table.scrollIntoViewIfNeeded();
      await testInfo.attach(`worst-case-${viewport.width}x${viewport.height}`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });

      const row = rows(page).nth(2);
      const rowPlayer = await row.locator(".who-name").getAttribute("href");
      await tapMiddle(page, row.locator("td.c-tr"));
      await expect(page).toHaveURL(new RegExp(`${rowPlayer}$`));

      await openBoard(page, "live");
      await findBox(page).fill("Synthetic");
      await tapMiddle(page, findButton(page));
      await expect(page).toHaveURL(/[?&]q=Synthetic/);

      await openBoard(page, "live");
      await tapMiddle(page, page.getByRole("link", { name: "At Reset", exact: true }));
      await expect(page).toHaveURL(/view=daily/);
    });
  }
});

test("arrow keys move through rank search results and the board", async ({ page }) => {
  await page.goto("/leaderboards/tracked?view=live&page=1&q=Synthetic");
  const results = hits(page);
  await expect(results.nth(1)).toBeVisible();
  // Retries until the page's scripts are running and handle the arrow keys.
  await expect(async () => {
    await findBox(page).press("ArrowDown");
    await expect(results.first()).toBeFocused({ timeout: 1_000 });
  }).toPass();
  await page.keyboard.press("ArrowDown");
  await expect(results.nth(1)).toBeFocused();
  // Up from the first match returns to the search box.
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("ArrowUp");
  await expect(findBox(page)).toBeFocused();

  await page.goto("/leaderboards/tracked?view=live&page=1");
  const links = page.locator(".rk-table tbody tr .who-name");
  await expect(async () => {
    await links.first().focus();
    await page.keyboard.press("ArrowDown");
    await expect(links.nth(1)).toBeFocused({ timeout: 1_000 });
  }).toPass();
  for (let step = 1; step < 30; step += 1) await page.keyboard.press("ArrowDown");
  await expect(links.nth(30)).toBeFocused();
  await expect(links.nth(30)).toBeInViewport();
  const href = await links.nth(30).getAttribute("href");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`${href}$`));
});
