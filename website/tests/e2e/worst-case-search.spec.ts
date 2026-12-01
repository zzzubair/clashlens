import { decodePageData, encodePageData } from "./helpers/player-page";
import { expect, test, type Locator, type Page } from "@playwright/test";

// Real Clash names at their limits: styled letters, right-to-left, wide scripts,
// Thai marks above and below, emoji and one letter.
const worstCaseNames = [
  "ᴷᴵᴺᴳ ᴼᶠ ᴸᴱᴳᴱᴺᴰ",
  "محمد الأسطورة 👑",
  "王者荣耀最强部落战神无敌",
  "ผู้เล่นเทพตำนานี้",
  "J",
];

// Suggestions and submitted searches come from the real backend; only the saved
// synthetic names and clan are swapped for worst-case ones and a worst-case
// profile is added on the way to the browser.
async function serveWorstCaseSearch(page: Page) {
  const rewrite = (input: unknown): unknown => {
    let index = 0;
    const edit = (value: unknown): unknown => {
      if (typeof value === "string") {
        if (/^Synthetic Clasher \d{3}$/.test(value))
          return worstCaseNames[index++ % worstCaseNames.length];
        return value === "Synthetic Clan" ? "中华联盟总部永远第一名" : value;
      }
      if (Array.isArray(value)) return value.map(edit);
      if (value === null || typeof value !== "object") return value;
      const result = Object.fromEntries(
        Object.entries(value).map(([key, item]) => [key, edit(item)]),
      );
      if (Array.isArray(result.users)) {
        // Usernames allow 32 characters with no spaces.
        result.users.unshift({
          username: "m".repeat(32),
          displayName: "M".repeat(80),
          linkedPlayerCount: 1,
        });
      }
      return result;
    };
    const data = edit(input);
    expect(index, "the response includes synthetic players to replace").toBeGreaterThan(
      0,
    );
    return data;
  };
  await page.route(/\.data\?/, async (route) => {
    const response = await route.fetch();
    const data = rewrite(decodePageData<unknown>(await response.text()));
    await route.fulfill({ response, body: encodePageData(data) });
  });
  await page.route(/\/resources\/players\/search\?/, async (route) => {
    const response = await route.fetch();
    const data = rewrite(await response.json());
    await route.fulfill({ response, json: data });
  });
}

// Home's field shows its matches in a named region; the header dialog's list is
// the listbox itself.
function suggestionsOf(page: Page, where: "home" | "header") {
  return where === "home"
    ? page.getByRole("region", { name: "Player and profile search suggestions" })
    : page.getByRole("dialog", { name: "Find a player" }).getByRole("listbox", {
        name: "Matches",
      });
}

async function typeSearch(input: Locator, suggestions: Locator, checkFit = true) {
  // Typing before the page has started up is lost, so type again until it lands.
  await expect(async () => {
    await input.fill("Synthetic Clasher 00");
    await expect(suggestions).toContainText(worstCaseNames[1], { timeout: 2_000 });
  }).toPass();
  await expect(suggestions).toContainText("@" + "m".repeat(32));
  if (!checkFit) return;
  // Nothing inside the suggestions scrolls sideways either.
  expect(await suggestions.evaluate((list) => list.scrollWidth - list.clientWidth)).toBe(
    0,
  );
}

async function expectNoSidewaysScroll(page: Page) {
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    ),
  ).toBeLessThanOrEqual(0);
}

// Scroll to the last suggestion like a finger would, then check a tap on its
// middle lands on it rather than off screen or on something drawn over it.
async function expectLastSuggestionTappable(suggestions: Locator) {
  const reached = await suggestions
    .getByRole("option")
    .last()
    .evaluate((link) => {
      link.scrollIntoView({ block: "nearest" });
      const box = link.getBoundingClientRect();
      const hit = document.elementFromPoint(
        box.left + box.width / 2,
        box.top + box.height / 2,
      );
      return hit !== null && link.contains(hit);
    });
  expect(reached).toBe(true);
}

test("home suggestions fit a 320 px phone with worst-case names", async ({ page }) => {
  await serveWorstCaseSearch(page);
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto("/");
  await typeSearch(
    page.getByRole("searchbox", { name: "Search players and Clash Lens profiles" }),
    suggestionsOf(page, "home"),
  );
  await expectLastSuggestionTappable(suggestionsOf(page, "home"));
  await expectNoSidewaysScroll(page);
});

for (const viewport of [
  { width: 750, height: 342 },
  { width: 640, height: 400 },
]) {
  test(`header search stays on screen at ${viewport.width}x${viewport.height}`, async ({
    page,
  }) => {
    await serveWorstCaseSearch(page);
    await page.setViewportSize(viewport);
    await page.goto("/blog");
    const input = page
      .getByRole("dialog", { name: "Find a player" })
      .getByRole("searchbox", { name: "Name, player tag or Clash Lens user" });
    await expect(async () => {
      if (!(await input.isVisible()))
        await page
          .getByRole("banner")
          .getByRole("button", { name: "Find a player" })
          .click();
      await expect(input).toBeFocused({ timeout: 1_000 });
    }).toPass();
    const suggestions = suggestionsOf(page, "header");
    await typeSearch(input, suggestions);
    await expectLastSuggestionTappable(suggestions);
    // The list scrolls inside the sheet; the sheet and its input stay on screen.
    const panel = (await page.locator("dialog.search-sheet").boundingBox())!;
    expect(panel.y + panel.height).toBeLessThanOrEqual(viewport.height);
    const field = (await input.boundingBox())!;
    expect(field.y).toBeGreaterThanOrEqual(0);
    expect(field.y + field.height).toBeLessThanOrEqual(viewport.height);
    await expectNoSidewaysScroll(page);
  });
}

test("a long profile name wraps in search results on a 320 px phone", async ({
  page,
}) => {
  await serveWorstCaseSearch(page);
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto("/");
  const input = page.getByRole("searchbox", {
    name: "Search players and Clash Lens profiles",
  });
  // Suggestions showing means the page is ready to search without reloading.
  await typeSearch(input, suggestionsOf(page, "home"), false);
  await input.press("Enter");
  // Other tests may have saved profiles that match too; check only the long one.
  const result = page
    .getByRole("region", { name: "Clash Lens profiles" })
    .locator("a.sr-hit", { hasText: "@" + "m".repeat(32) });
  await expect(result).toBeVisible();
  await expectNoSidewaysScroll(page);
  const card = (await result.boundingBox())!;
  expect(card.x + card.width).toBeLessThanOrEqual(320);
  // The whole name shows, wrapped over more than one line, not cut short.
  const name = result.locator(".sr-name");
  expect(await name.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect((await name.boundingBox())!.height).toBeGreaterThan(30);
});
