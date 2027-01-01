import { expect, test, type Page } from "@playwright/test";

import {
  ensureAccount,
  expectNoPageErrors,
  expectNoSeriousAccessibilityViolations,
  linkPlayer,
  signIn,
  trackPageErrors,
} from "./helpers/account";
import { websiteOrigin } from "../fixtures/test-values";

const FINALS = "/leaderboards/tracked/finals";
const OLDEST = "6 Oct – 2 Nov 2025";
const OLDEST_FINALS = `${FINALS}?season=1759726800`;

async function pick(page: Page, season: string) {
  await page
    .getByRole("combobox", { name: "Season", exact: true })
    .selectOption({ label: season });
}

async function link(page: Page, tag: string) {
  await page.goto("/account/verify-player");
  await linkPlayer(page, tag);
}

test("each Clasher sees only their own finishes over the public End of Season Leaderboard", async ({
  browser,
}) => {
  test.setTimeout(240_000);
  const phone = {
    baseURL: websiteOrigin,
    viewport: { width: 390, height: 844 },
    hasTouch: true,
  };
  const contexts = await Promise.all(
    ["en-GB", "en-GB", "de-DE"].map((locale) => browser.newContext({ ...phone, locale })),
  );
  try {
    const [page, otherPage, visitor] = await Promise.all(
      contexts.map((context) => context.newPage()),
    );
    await signIn(page, "3701");
    await ensureAccount(page, "finalsowner", "Finals Owner");
    await link(page, "#Q00U0");
    await link(page, "#Q0002");
    await signIn(otherPage, "3702");
    await ensureAccount(otherPage, "finalsother", "Finals Other");
    await link(otherPage, "#Q00U2");

    const errors = trackPageErrors(page);
    await page.goto("/leaderboards/tracked?view=live&page=1");
    const menu = page.getByRole("combobox", { name: "Season", exact: true });
    await expect(menu.locator("option:checked")).toHaveText("Current season");
    await expect(page.getByRole("link", { name: "End of Season" })).toHaveCount(0);
    await pick(page, OLDEST);
    await expect(page).toHaveURL(new RegExp(`${FINALS}\\?season=1759726800`));
    const search = page.getByRole("searchbox", { name: "Find a player" });
    const matches = page.locator(".rank-search-results li");
    await search.fill("finalist");
    await search.press("Enter");
    await expect(page).toHaveURL(/q=finalist/);
    await pick(page, "13 Jul – 9 Aug 2026");
    await expect(page.getByText(/No players .* match “finalist”/)).toBeVisible();
    await pick(page, OLDEST);
    await expect(matches).toHaveCount(20);
    const mine = page.getByRole("region", { name: "My finishes" });
    await expect(mine).toBeInViewport({ ratio: 1 });
    await expect(mine.getByRole("listitem")).toHaveText([
      /Rank #12.*5,924 trophies/,
      /Rank #52.*5,788 trophies/,
    ]);
    await expectNoSeriousAccessibilityViolations(page);

    const table = page.getByRole("table", { name: "End of Season Leaderboard" });
    await expect(table.getByText("You", { exact: true })).toHaveCount(1);
    await expect(table.getByRole("row").filter({ hasText: "#Y0009" })).not.toContainText(
      "You",
    );
    await mine.getByRole("link", { name: /#52/ }).click();
    const row = table.getByRole("row").filter({ hasText: "#Q00U0" });
    await expect(row).toBeFocused();
    await expect(row).toBeInViewport();
    await expect(row).toContainText("5,788");

    await search.fill("finalist 061");
    await pick(page, "13 Jul – 9 Aug 2026");
    await expect(page.getByText(/No players .* match “finalist 061”/)).toBeVisible();
    await expect(search).toHaveValue("finalist 061");
    await expect(mine.getByRole("listitem")).toHaveText([
      /Rank #2.*5,830 trophies/,
      /Not in this list/,
    ]);
    await expect(page.getByText(/unranked/i)).toHaveCount(0);
    await search.fill("");
    await pick(page, "10 Aug – 6 Sep 2026 (not available)");
    await expect(page).not.toHaveURL(/q=/);
    await expect(
      page.getByRole("heading", { name: "Final standings not available" }),
    ).toBeVisible();
    await expect(mine).toHaveCount(0);
    await pick(page, "Current season");
    await expect(page.getByRole("heading", { name: "Live Leaderboard" })).toBeVisible();
    await page.goBack();
    await page.getByRole("link", { name: "Back to Current season" }).click();
    await expect(page.getByRole("heading", { name: "Live Leaderboard" })).toBeVisible();
    expectNoPageErrors(errors);

    await otherPage.goto(`${OLDEST_FINALS}&username=finalsowner&player=%23Q00U0`);
    await expect(
      otherPage.getByRole("region", { name: "My finishes" }).getByRole("listitem"),
    ).toHaveText([/Rank #5.*5,980 trophies/]);
    await visitor.goto(OLDEST_FINALS);
    await expect(
      visitor.getByRole("table", { name: "End of Season Leaderboard" }),
    ).toContainText("5,924");
    await expect(visitor.getByRole("region", { name: "My finishes" })).toHaveCount(0);

    for (const width of [320, 360, 390]) {
      await visitor.setViewportSize({ width, height: 740 });
      for (const path of [OLDEST_FINALS, "/leaderboards/tracked?view=live&page=1"]) {
        await visitor.goto(path);
        const search = (await visitor.locator(".rank-search-controls").boundingBox())!;
        const menu = (await visitor.locator(".season-menu select").boundingBox())!;
        expect(menu.x).toBeGreaterThanOrEqual(search.x + search.width);
        expect(Math.abs(menu.y - search.y)).toBeLessThan(10);
        expect(menu.height).toBeGreaterThanOrEqual(44);
        expect(
          await visitor.evaluate(
            () => document.documentElement.scrollWidth - window.innerWidth,
          ),
        ).toBeLessThanOrEqual(0);
      }
      const live = visitor.getByRole("link", { name: "Live", exact: true });
      expect((await live.boundingBox())!.width).toBeGreaterThanOrEqual(44);
    }
    await visitor.setViewportSize(phone.viewport);

    const visitorErrors = trackPageErrors(visitor);
    await visitor.goto(`${OLDEST_FINALS}&rank=2`);
    const finals = visitor.getByRole("table", { name: "End of Season Leaderboard" });
    const focusedRank = () =>
      visitor.evaluate(
        () => document.activeElement?.closest("tr")?.querySelector("td")?.textContent,
      );
    await expect.poll(focusedRank).toBe("2");
    for (const rank of ["3", "4", "5"]) {
      await visitor.keyboard.press("ArrowDown");
      expect(await focusedRank()).toBe(rank);
    }
    await visitor.getByRole("searchbox", { name: "Find a player" }).fill("finalist 061");
    await visitor.keyboard.press("Enter");
    await expect(finals.getByText("Finalist 061", { exact: true })).toHaveCount(0);
    await visitor.getByRole("link", { name: /Finalist 061.*Rank 61.*5,774/ }).click();
    const beyondPageOne = finals.getByRole("row").filter({ hasText: "#Y00PY" });
    await expect(beyondPageOne).toBeFocused();
    await expect(beyondPageOne).toBeInViewport();
    await visitor.goto(`${OLDEST_FINALS}&rank=12`);
    const jumped = finals.getByRole("row").filter({ hasText: "#Q0002" });
    await expect(jumped).toBeFocused();
    expectNoPageErrors(visitorErrors);
    const trophies = (await jumped.getByText("5,924").boundingBox())!;
    await visitor.touchscreen.tap(trophies.x + 5, trophies.y + trophies.height / 2);
    await expect(visitor).toHaveURL(/\/players\/%23Q0002$/);

    for (const [path, own] of [
      [OLDEST_FINALS, 'id="my-finishes-title"'],
      [OLDEST_FINALS.replace("?", ".data?"), '"finish"'],
    ] as const) {
      const shown = [];
      for (const context of [...contexts, contexts[0]!]) {
        const response = await context.request.get(path);
        expect(response.ok()).toBeTruthy();
        expect(response.headers()["cache-control"]).toBe("private, no-store");
        shown.push((await response.text()).includes(own));
      }
      expect(shown).toEqual([true, true, false, true]);
    }
  } finally {
    await Promise.all(contexts.map((context) => context.close()));
  }
});
