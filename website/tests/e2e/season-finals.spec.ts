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

// Zubair, 29 Dec 2026: linked accounts' official finishes show at once on a
// past Season's board, matched by tag, each with a jump to its row; the board
// stays public, and nobody sees or is served anyone else's.
test("each Clasher sees only their own finishes over the public Season finals", async ({
  browser,
}) => {
  test.setTimeout(240_000);
  const phone = { baseURL: websiteOrigin, viewport: { width: 390, height: 844 } };
  const contexts = await Promise.all([1, 2, 3].map(() => browser.newContext(phone)));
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
    await page.getByRole("link", { name: "Finals", exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`${FINALS}$`));
    await pick(page, OLDEST);
    const mine = page.getByRole("region", { name: "My finishes" });
    await expect(mine).toBeInViewport({ ratio: 1 });
    await expect(mine.getByRole("listitem")).toHaveText([
      /Rank #12.*5,924 trophies/,
      /Rank #52.*5,788 trophies/,
    ]);
    await expectNoSeriousAccessibilityViolations(page);

    // Rank 3 finished under the name #Q0002 has now.
    const table = page.getByRole("table", { name: "Season finals" });
    await expect(table.getByText("You", { exact: true })).toHaveCount(1);
    await expect(table.getByRole("row").filter({ hasText: "#Y0009" })).not.toContainText(
      "You",
    );
    await mine.getByRole("link", { name: /#52/ }).click();
    const row = table.getByRole("row").filter({ hasText: "#Q00U0" });
    await expect(row).toBeFocused();
    await expect(row).toBeInViewport();
    await expect(row).toContainText("5,788");

    await pick(page, "13 Jul – 9 Aug 2026");
    await expect(mine.getByRole("listitem")).toHaveText([
      /Rank #2.*5,830 trophies/,
      /Not in this list/,
    ]);
    await expect(page.getByText(/unranked/i)).toHaveCount(0);
    await pick(page, "10 Aug – 6 Sep 2026 (not available)");
    await expect(
      page.getByRole("heading", { name: "Final standings not available" }),
    ).toBeVisible();
    await expect(mine).toHaveCount(0);
    expectNoPageErrors(errors);

    await otherPage.goto(`${OLDEST_FINALS}&username=finalsowner&player=%23Q00U0`);
    await expect(
      otherPage.getByRole("region", { name: "My finishes" }).getByRole("listitem"),
    ).toHaveText([/Rank #5.*5,980 trophies/]);
    await visitor.goto(OLDEST_FINALS);
    await expect(visitor.getByRole("table", { name: "Season finals" })).toContainText(
      "5,924",
    );
    await expect(visitor.getByRole("region", { name: "My finishes" })).toHaveCount(0);

    // The page and its data answer each visitor afresh, in whatever order they ask.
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
