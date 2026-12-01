import { expect, test } from "@playwright/test";

import { ensureAccount, signIn } from "./helpers/account";

// The phone's More menu is gone; the account menu is the one pop-out left, so
// it carries the check that the grow replays on every open.
// A trace's page snapshots restyle closed menus, hiding a grow that fails to replay.
test.use({
  viewport: { width: 390, height: 844 },
  isMobile: true,
  hasTouch: true,
  trace: "off",
});

test("on a phone, the account menu grows open again on every open, not only the first", async ({
  page,
}) => {
  await signIn(page);
  await ensureAccount(page, "lensscout", "Lens Scout");
  await page.goto("/blog");
  await page.waitForLoadState("networkidle");
  const menu = page.locator("header.bar details.pop");
  // The faintest the menu looks over the frames drawn just after it is tapped.
  const faintest = () =>
    page.evaluate(
      () =>
        new Promise<number>((resolve) => {
          document
            .querySelector<HTMLElement>("header.bar details.pop > summary")!
            .click();
          const panel = document.querySelector("header.bar details.pop .pop-panel")!;
          const start = performance.now();
          let least = 1;
          const frame = () => {
            least = Math.min(least, Number(getComputedStyle(panel).opacity));
            if (performance.now() - start < 120) requestAnimationFrame(frame);
            else resolve(least);
          };
          requestAnimationFrame(frame);
        }),
    );
  for (let open = 1; open <= 3; open++) {
    expect(await faintest(), `open ${open}`).toBeLessThan(0.5);
    await menu.locator("summary").click();
    await expect(menu).not.toHaveAttribute("open");
    // Let the grow finish, so the next one is a fresh start.
    await page.waitForTimeout(300);
  }
});
