import { devices, expect, test, type Locator, type Page } from "@playwright/test";

// WebKit with an iPhone or iPad screen and a finger instead of a mouse.
test.use({ defaultBrowserType: "webkit" });

// iPhone Safari never focuses a tapped link, so the search box loses focus to
// nothing. The Linux WebKit these tests run on does focus it, so act like Safari.
async function tapLikeSafari(page: Page) {
  await page.addInitScript(() => {
    window.addEventListener("mousedown", (event) => {
      if (event.defaultPrevented || !(event.target as Element).closest("a[href]")) return;
      event.preventDefault();
      (document.activeElement as HTMLElement | null)?.blur();
    });
  });
}

async function tapSuggestion(page: Page, input: Locator, scope: Locator) {
  const suggestion = scope
    .getByRole("listbox", { name: "Matches" })
    .getByRole("option")
    .first();
  // Typing before the page has started up is lost, so type again until it lands.
  await expect(async () => {
    await input.fill("Synthetic Clasher 00");
    await expect(suggestion).toBeVisible({ timeout: 2_000 });
  }).toPass();
  const href = (await suggestion.getAttribute("href"))!;
  await suggestion.tap();
  await expect(page).toHaveURL(href);
}

for (const name of ["iPhone 13", "iPad Mini"] as const) {
  test.describe(`on ${name}`, () => {
    const { viewport, userAgent, deviceScaleFactor, isMobile, hasTouch } = devices[name];
    test.use({ viewport, userAgent, deviceScaleFactor, isMobile, hasTouch });

    test("tapping a home search suggestion opens that player", async ({ page }) => {
      await tapLikeSafari(page);
      await page.goto("/");
      const input = page.getByRole("searchbox", {
        name: "Search players and Clash Lens profiles",
      });
      await input.tap();
      await tapSuggestion(page, input, page.locator(".fp-search"));
    });

    test("tapping a header search suggestion opens that player", async ({ page }) => {
      await tapLikeSafari(page);
      await page.goto("/blog");
      const dialog = page.getByRole("dialog", { name: "Find a player" });
      const input = dialog.getByRole("searchbox", {
        name: "Name, player tag or Clash Lens user",
      });
      await expect(async () => {
        if (!(await input.isVisible()))
          await page
            .getByRole("banner")
            .getByRole("button", { name: "Find a player" })
            .tap();
        await expect(input).toBeFocused({ timeout: 1_000 });
      }).toPass();
      await tapSuggestion(page, input, dialog);
    });
  });
}
