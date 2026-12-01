import { expect, test } from "@playwright/test";

import { websiteOrigin } from "../fixtures/test-values";
import {
  ensureAccount,
  expectNoPageErrors,
  linkPlayer,
  signIn,
  trackPageErrors,
} from "./helpers/account";

// A fake Clash API player in Legend League that no other browser test links.
const TAG = "#Q00VP";

test("a streamer sets up the Stream overlay, OBS shows it live at stream size, and a new link retires the old one", async ({
  browser,
  page,
}) => {
  test.setTimeout(150_000);
  const errors = trackPageErrors(page);
  await page.route("**/authorize?*", async (route) => {
    const url = new URL(route.request().url());
    url.searchParams.set("login_hint", "fixture-google-subject-3301");
    await route.continue({ url: url.href });
  });
  await signIn(page);
  await ensureAccount(page, "lensstream", "Lens Stream");

  await page.goto("/account/verify-player");
  await linkPlayer(page, TAG);

  // The profile's tools lead to it, next to Discord alerts.
  await page.getByRole("link", { name: /^Stream overlay/ }).click();
  await expect(page).toHaveURL(/\/account\/obs-overlay$/);
  await expect(page.getByRole("radio", { name: new RegExp(TAG) })).toBeChecked();
  const address = page.getByLabel("Overlay address");
  const firstLink = await address.inputValue();
  expect(firstLink).toMatch(/\/o\/[A-Za-z0-9_-]{22}$/);
  const saved = page.getByRole("status").filter({ hasText: /Saved|save by themselves/ });

  // A slim strip along the top, with made-up battles on. A click before the
  // page's script starts does nothing (CI, 22 Oct 2026), so click again.
  await expect(async () => {
    await page.locator(".obs-shape", { hasText: "Slim strip" }).click();
    await expect(page.getByLabel("Width")).toHaveValue("1110", { timeout: 1_000 });
  }).toPass();
  await page.getByRole("button", { name: "Start demo" }).click();
  await expect(page.getByRole("button", { name: "Stop demo" })).toBeVisible();
  await expect(saved).toHaveText("Saved. Your overlay in OBS updates within 3 seconds.");

  // OBS: a browser source the size of the whole stream, with nothing signed in.
  const obs = await browser.newContext({
    baseURL: websiteOrigin,
    viewport: { width: 1920, height: 1080 },
  });
  const source = await obs.newPage();
  const sourceErrors = trackPageErrors(source);
  await source.goto(new URL(firstLink).pathname);
  const overlay = source.locator(".obs-overlay");
  await expect(overlay).toHaveClass(/ov-strip/);
  await expect(source.getByRole("banner")).toHaveCount(0);
  await expect(source.locator("nav.tabbar")).toHaveCount(0);
  await expect(source.locator("footer")).toHaveCount(0);
  expect(
    await source.evaluate(() => getComputedStyle(document.body).backgroundColor),
  ).toBe("rgba(0, 0, 0, 0)");
  // Placed where the streamer put it, the size they gave, with the quiet mark.
  const box = await source.locator(".ov-box").boundingBox();
  expect(box).toMatchObject({ x: 40, y: 40, width: 1110 });
  await expect(source.getByText("clashlens.net")).toBeVisible();
  // The first made-up battle lands within a second or two, with its pop-up.
  await expect(source.locator(".ov-sq:not(.ov-open)")).not.toHaveCount(0);
  await expect(source.locator(".ov-toast.ov-show")).toBeVisible({ timeout: 15_000 });

  // A change on the account page reaches OBS within a few seconds.
  await page.locator(".obs-seg label", { hasText: "Dark" }).click();
  await expect(overlay).toHaveClass(/ov-dark-text/, { timeout: 8_000 });
  await page.getByRole("button", { name: "Stop demo" }).click();
  await expect(source.locator(".ov-name")).not.toHaveText("Demo player", {
    timeout: 8_000,
  });

  expectNoPageErrors(sourceErrors);

  // A new link retires the old one for good: OBS on it shows nothing.
  await page.getByRole("button", { name: "Make a new link" }).click();
  await page.getByRole("button", { name: "Yes, make new link" }).click();
  await expect
    .poll(async () => {
      const value = await address.inputValue();
      return value !== firstLink && /\/o\/[A-Za-z0-9_-]{22}$/.test(value);
    })
    .toBe(true);
  const secondLink = await address.inputValue();
  await expect(source.locator(".ov-stage")).toBeEmpty({ timeout: 8_000 });
  expect(
    (await source.request.get(`${new URL(firstLink).pathname}/settings`)).status(),
  ).toBe(404);
  await source.goto(new URL(secondLink).pathname);
  await expect(source.locator(".obs-overlay")).toHaveClass(/ov-strip/);
  await expect(source.locator(".ov-name")).toBeVisible();

  // A smaller stream keeps the overlay inside it.
  await page.getByLabel("Width").fill("1800");
  await page.getByLabel("Height").fill("800");
  await page.getByLabel("Height").press("Enter");
  await expect(page.getByLabel("Width")).toHaveValue("1800");
  await page.getByLabel("Stream size").selectOption("1280x720");
  await expect(page.getByLabel("Width")).toHaveValue("1280");
  await expect(page.getByLabel("Height")).toHaveValue("720");
  const settingsOf = async () =>
    (await (await source.request.get(`${new URL(secondLink).pathname}/settings`)).json())
      .settings as Record<string, string>;
  await expect.poll(settingsOf).toMatchObject({ cw: "1280", w: "1280", h: "720" });

  // A choice changed back while its save is still on the way is saved after it.
  let sent: () => void = () => {};
  const sending = new Promise<void>((resolve) => {
    sent = () => resolve();
  });
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = () => resolve();
  });
  await page.route(
    "**/account/obs-overlay/save",
    async (route) => {
      sent();
      await held;
      await route.continue();
    },
    { times: 1 },
  );
  await page.locator(".obs-seg label", { hasText: "Light" }).click();
  await sending;
  await page.locator(".obs-seg label", { hasText: "Dark" }).click();
  const lightLanded = page.waitForResponse("**/account/obs-overlay/save");
  release();
  await lightLanded;
  await expect.poll(settingsOf).toMatchObject({ text: "dark" });
  await expect(saved).toHaveText("Saved. Your overlay in OBS updates within 3 seconds.");

  // An overlay saved bigger than its stream is brought inside it on reopening,
  // and OBS gets the corrected size too.
  const tag = await page.getByRole("radio", { name: new RegExp(TAG) }).inputValue();
  const oversized = await page.request.post("/account/obs-overlay/save", {
    headers: { Origin: new URL(page.url()).origin },
    form: {
      intent: "save",
      tag,
      settings: JSON.stringify({
        w: "1800",
        h: "800",
        x: "0",
        y: "0",
        cw: "1280",
        ch: "720",
      }),
    },
  });
  expect(oversized.ok()).toBeTruthy();
  await page.reload();
  await expect(page.getByLabel("Width")).toHaveValue("1280");
  await expect.poll(settingsOf).toMatchObject({ w: "1280", h: "720", text: "light" });

  // On a touch phone Stream size and the pop-up choice are a thumb's height,
  // and a tap low on the pop-up's label still flips it.
  const phone = await browser.newContext({
    baseURL: websiteOrigin,
    storageState: await page.context().storageState(),
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });
  const phonePage = await phone.newPage();
  await phonePage.goto("/account/obs-overlay");
  const popup = phonePage.locator(".obs-toggle");
  for (const control of [phonePage.getByLabel("Stream size"), popup]) {
    expect((await control.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
  // Scrolled up from below, as a thumb brings it out from under the preview
  // that stays at the top, to just above the bottom tab bar.
  await popup.evaluate((node) => {
    node.scrollIntoView({ block: "end" });
    const bar = document.querySelector("nav.tabbar")?.getBoundingClientRect();
    if (bar && bar.height > 0) scrollBy(0, bar.height + 8);
  });
  const popupBox = (await popup.boundingBox())!;
  const popupChoice = popup.getByRole("checkbox");
  const popupWasOn = await popupChoice.isChecked();
  await expect(async () => {
    await phonePage.touchscreen.tap(
      popupBox.x + popupBox.width - 4,
      popupBox.y + popupBox.height - 2,
    );
    await expect(popupChoice).toBeChecked({ checked: !popupWasOn, timeout: 1_000 });
  }).toPass();
  await phone.close();

  // Signed out in the meantime, a change is not saved, and the page says so.
  await page.context().clearCookies();
  await page.locator(".obs-seg label", { hasText: "Dark" }).click();
  await expect(page.locator(".obs-saved")).toHaveText(
    "Not saved. Check your connection.",
  );
  expect((await settingsOf()).text).toBe("light");

  await obs.close();
  expectNoPageErrors(errors);
});
