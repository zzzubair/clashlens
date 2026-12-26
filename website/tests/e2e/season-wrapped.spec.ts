import { readFile } from "node:fs/promises";

import { expect, test, type Page } from "@playwright/test";

import type { SummarizedSeasonRef } from "../../app/lib/contracts";
import type { Wrapped } from "../../app/lib/wrapped";
import { mapWrapped } from "../../app/services/wrapped.server";
import { wrappedPayload } from "../fixtures/season-wrapped";
import {
  expectNoPageErrors,
  expectNoSeriousAccessibilityViolations,
  trackPageErrors,
} from "./helpers/account";
import { decodePageData, encodePageData } from "./helpers/player-page";

const PLAYER = "/players/%232PP";
const PATH = `${PLAYER}/wrapped`;
const SEASON = "1783918800";
const ENDED = Date.parse("2026-08-10T05:00:00Z");

type Saved = Record<string, { data?: Record<string, unknown> }>;

async function savedData(page: Page, path: string) {
  const response = await page.request.get(`${path}.data`);
  expect(response.ok()).toBe(true);
  return decodePageData<Saved>(await response.text());
}

async function openWith(page: Page, path: string, saved: Saved) {
  saved.root!.data!.newLook = true;
  await page.route(`**${path}.data*`, (request) =>
    request.fulfill({ contentType: "text/x-script", body: encodePageData(saved) }),
  );
  await page.goto("/blog");
  await page.waitForFunction(() => "__reactRouterDataRouter" in window);
  await page.evaluate((path) => {
    history.pushState(null, "", path);
    dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

const wrappedData = (wrapped: Wrapped) => ({
  data: {
    tag: "#2PP",
    wrapped,
    missing: null,
    error: null,
    origin: "https://clashlens.example",
  },
});

async function openWrapped(page: Page, wrapped: Wrapped) {
  const { root } = await savedData(page, PLAYER);
  await openWith(page, PATH, { root, "routes/player-wrapped": wrappedData(wrapped) });
  return root;
}

const JUNE = {
  seasonId: "1781499600",
  seasonStart: "2026-06-15T05:00:00+00:00",
  seasonEnd: "2026-07-13T05:00:00+00:00",
};

async function openTwoSeasons(page: Page) {
  const july = finished();
  july.seasons = [...july.seasons, JUNE];
  const june = structuredClone(july);
  Object.assign(june.story!.season, JUNE, { officialFinalRank: 88, finalTrophies: 6001 });
  const root = await openWrapped(page, july);
  await page.route(`**${PATH}.data?*season=${JUNE.seasonId}*`, (request) =>
    request.fulfill({
      contentType: "text/x-script",
      body: encodePageData({ root, "routes/player-wrapped": wrappedData(june) }),
    }),
  );
}

const finished = () => mapWrapped(wrappedPayload(), "#2PP");

function waiting(): Wrapped {
  const wrapped = finished();
  return { ...wrapped, waiting: wrapped.seasons, seasons: [], story: null };
}

test("Wrapped stays closed, with no way in, until it is switched on", async ({
  page,
}) => {
  const answer = await page.goto(PATH);
  expect(answer?.status()).toBe(404);
  await expect(page.locator(".wr-deck, .wr-card, .wr-empty")).toHaveCount(0);
  const player = (await savedData(page, PLAYER))["routes/player"]!.data!;
  expect(player.wrappedAtMs).toBeNull();
});

const slide = (page: Page) => page.locator(".wr-slide");

const letCheckerReadBoards = (page: Page) =>
  page.addStyleTag({
    content: ".wr-deck *::before, .wr-deck *::after { content: none !important }",
  });

for (const scheme of ["light", "dark"] as const) {
  test(`every slide of the story reads clearly in the ${scheme} theme on a phone`, async ({
    page,
  }) => {
    const errors = trackPageErrors(page);
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
    await page.setViewportSize({ width: 375, height: 800 });
    await openWrapped(page, finished());
    await letCheckerReadBoards(page);
    await expect(page.locator("html")).toHaveAttribute("data-theme", scheme);
    await expect(page.locator(".site-header")).toBeHidden();
    await expect(page.locator(".page-footer")).toBeHidden();
    const titles = [
      "Your Season",
      "Your Season's arc",
      "Where you landed",
      "On the attack",
      "Holding the line",
      "Signature army",
      "Your danger hour",
      "Your Legend Persona",
    ];
    for (const [index, title] of titles.entries()) {
      await expect(slide(page)).toHaveAttribute(
        "aria-label",
        `${index + 1} of 8: ${title}`,
      );
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, title).toBeLessThanOrEqual(0);
      await expectNoSeriousAccessibilityViolations(page);
      await page.keyboard.press("ArrowRight");
    }
    await expect(slide(page)).toContainText("Brick Wall");
    await expect(slide(page).locator(".wr-poster-frame img")).toHaveAttribute(
      "alt",
      /Brick Wall\. Official final rank #1,234 on 8,893 trophies\./,
    );
    expectNoPageErrors(errors);
  });
}

test("the story moves by tap, key, swipe, progress bar and skip", async ({ page }) => {
  const errors = trackPageErrors(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 390, height: 844 });
  await openWrapped(page, finished());
  const at = (number: number) =>
    expect(slide(page)).toHaveAttribute("aria-label", new RegExp(`^${number} of 8:`));
  await at(1);
  await expect(page.locator(".wr-fill")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Pause story" })).toHaveCount(0);
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await at(2);
  await expect(slide(page)).toContainText(
    "Your highest recorded place on the Clash Lens board",
  );

  const stage = await page.locator(".wr-stage").boundingBox();
  const tap = (share: number) =>
    page.mouse.click(stage!.x + stage!.width * share, stage!.y + stage!.height * 0.15);
  await tap(0.85);
  await at(3);
  await expect(slide(page)).toContainText("#1,234");
  await tap(0.1);
  await at(2);

  await page.keyboard.press("Space");
  await at(3);
  await page.keyboard.press("ArrowLeft");
  await at(2);

  const swipe = async (from: number, to: number) => {
    const y = stage!.y + stage!.height * 0.15;
    await page.mouse.move(stage!.x + stage!.width * from, y);
    await page.mouse.down();
    await page.mouse.move(stage!.x + stage!.width * to, y, { steps: 5 });
    await page.mouse.up();
  };
  await swipe(0.8, 0.2);
  await at(3);
  await swipe(0.2, 0.8);
  await at(2);

  await page.getByRole("button", { name: "Slide 6 of 8: Signature army" }).click();
  await at(6);
  await expect(slide(page)).toContainText("Revenge Thrower");

  await page.getByRole("button", { name: "Skip to poster" }).click();
  await at(8);
  await expect(page.getByRole("button", { name: "Skip to poster" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Next slide" })).toHaveCount(0);
  await page.getByRole("button", { name: "Replay story" }).click();
  await at(1);

  await expect(page.getByRole("link", { name: "Close Season Wrapped" })).toHaveAttribute(
    "href",
    "/players/%232PP",
  );
  await page.getByRole("link", { name: "All numbers" }).click();
  await expect(page).toHaveURL(new RegExp(`season=${SEASON}&view=all$`));
  await expect(page.locator(".wr-deck")).toHaveCount(0);
  await expect(page.locator(".site-header")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Signature army" })).toBeVisible();
  await expect(page.getByText("Revenge Thrower").first()).toBeVisible();
  await expectNoSeriousAccessibilityViolations(page);
  await page.getByRole("link", { name: "Play the story" }).click();
  await expect(page.locator(".wr-deck")).toBeVisible();
  expectNoPageErrors(errors);
});

test("the story plays itself, and pauses on the button or a held press", async ({
  page,
}) => {
  const errors = trackPageErrors(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await openWrapped(page, finished());
  const at = (number: number) =>
    expect(slide(page)).toHaveAttribute("aria-label", new RegExp(`^${number} of 8:`));
  const fill = page.locator(".wr-segment[aria-current=step] .wr-fill");
  const clock = () =>
    fill.evaluate((bar) => {
      const [animation] = bar.getAnimations();
      return {
        state: animation?.playState,
        seconds: getComputedStyle(bar).animationDuration,
      };
    });
  await at(1);
  expect(await clock()).toEqual({ state: "running", seconds: "5.5s" });
  await expect(slide(page)).toHaveAttribute("aria-label", /^2 of 8:/, {
    timeout: 15_000,
  });
  expect(await clock()).toEqual({ state: "running", seconds: "7s" });

  const stage = (await page.locator(".wr-stage").boundingBox())!;
  await page.mouse.move(stage.x + stage.width * 0.8, stage.y + stage.height * 0.15);
  await page.mouse.down();
  await expect.poll(async () => (await clock()).state).toBe("paused");
  await page.mouse.up();
  await at(2);
  await expect.poll(async () => (await clock()).state).toBe("running");

  await page.mouse.down();
  await expect.poll(async () => (await clock()).state).toBe("paused");
  await page.mouse.move(stage.x + stage.width * 0.5, 5);
  await page.mouse.up();
  await expect.poll(async () => (await clock()).state).toBe("running");
  await at(2);

  await page.getByRole("button", { name: "Pause story" }).click();
  expect((await clock()).state).toBe("paused");
  await page.keyboard.press("ArrowRight");
  await at(3);
  expect((await clock()).state).toBe("paused");
  await page.getByRole("button", { name: "Play story" }).click();
  expect(await clock()).toEqual({ state: "running", seconds: "7s" });

  await page.getByRole("button", { name: "Skip to poster" }).click();
  await at(8);
  await expect(page.locator(".wr-fill")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /(Pause|Play) story/ })).toHaveCount(0);
  expectNoPageErrors(errors);
});

test.describe("on a phone's touch screen", () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });

  test("the story answers taps and swipes on targets at least 44px each way", async ({
    page,
    context,
  }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await openTwoSeasons(page);
    const at = (number: number) =>
      expect(slide(page)).toHaveAttribute("aria-label", new RegExp(`^${number} of 8:`));
    await at(1);
    await page.touchscreen.tap(350, 150);
    await at(2);
    const targetsFit = async () => {
      for (const width of [360, 390]) {
        await page.setViewportSize({ width, height: 844 });
        const small = () =>
          page.locator(".wr-deck :is(a, button, select)").evaluateAll(
            (controls, screenWidth) =>
              controls
                .map((control) => {
                  const box = control.getBoundingClientRect();
                  return {
                    name: control.getAttribute("aria-label") ?? control.textContent,
                    shown: Math.min(box.right, screenWidth) - Math.max(box.left, 0),
                    height: box.height,
                  };
                })
                .filter(({ shown, height }) => shown < 44 || height < 44)
                .map(({ name, shown, height }) => `${name}: ${shown} by ${height}`),
            width,
          );
        await expect.poll(small, `${width}px wide`).toEqual([]);
      }
    };
    await targetsFit();
    await page.setViewportSize({ width: 320, height: 640 });
    const labelLines = page.locator(".wr-controls .wr-chip").evaluateAll((chips) =>
      chips
        .filter((chip) => chip.textContent)
        .map((chip) => {
          const label = document.createRange();
          label.selectNodeContents(chip);
          return `${chip.textContent}: ${label.getClientRects().length}`;
        }),
    );
    expect(await labelLines, "lines each button's words take at 320px wide").toEqual([
      "All numbers: 1",
      "Skip: 1",
    ]);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.getByRole("button", { name: "Pause story" }).tap();
    await expect(page.getByRole("button", { name: "Play story" })).toBeVisible();
    await targetsFit();
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(page.getByRole("button", { name: "Play story" })).toHaveCount(0);
    await at(2);
    const touch = await context.newCDPSession(page);
    const swipe = async (from: number, to: number) => {
      const point = (x: number) => ({ touchPoints: [{ x, y: 150 }] });
      const send = (type: "touchStart" | "touchMove" | "touchEnd", x?: number) =>
        touch.send("Input.dispatchTouchEvent", {
          type,
          ...(x === undefined ? { touchPoints: [] } : point(x)),
        });
      await send("touchStart", from);
      for (const share of [0.25, 0.5, 0.75, 1])
        await send("touchMove", from + (to - from) * share);
      await send("touchEnd");
    };
    await swipe(320, 80);
    await at(3);
    await swipe(80, 320);
    await at(2);
  });
});

for (const reducedMotion of ["reduce", "no-preference"] as const) {
  test(`the sun ${reducedMotion === "reduce" ? "stands at its next place at once" : "sinks to its next place"} with motion set to ${reducedMotion}`, async ({
    page,
  }) => {
    await page.clock.install();
    await page.emulateMedia({ reducedMotion });
    await openWrapped(page, finished());
    await expect(slide(page)).toHaveAttribute("aria-label", /^1 of 8:/);
    await page.clock.pauseAt(Date.now() + 60_000);
    const drawn = () =>
      page
        .locator(".wr-scene")
        .evaluate((scene) => (scene as HTMLCanvasElement).toDataURL());
    const opening = await drawn();
    await page.keyboard.press("ArrowRight");
    await expect(slide(page)).toHaveAttribute("aria-label", /^2 of 8:/);
    const atOnce = await drawn();
    await page.clock.runFor(1_000);
    const settled = await drawn();
    expect(settled).not.toBe(opening);
    expect(atOnce).toBe(reducedMotion === "reduce" ? settled : opening);
  });
}

test("changing Season redraws the poster and its link, and keeps the selector's keys", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openTwoSeasons(page);
  const season = page.getByRole("combobox", { name: "Season" });
  await season.selectOption(JUNE.seasonId);
  await expect(page).toHaveURL(new RegExp(`season=${JUNE.seasonId}`));
  await expect(season).toHaveValue(JUNE.seasonId);
  await season.focus();
  await page.keyboard.press("ArrowRight");
  await expect(slide(page)).toHaveAttribute("aria-label", /^1 of 8:/);
  await season.selectOption(SEASON);
  await expect(page).toHaveURL(new RegExp(`season=${SEASON}`));

  await page.getByRole("link", { name: "All numbers" }).click();
  const poster = page.locator(".wr-poster-frame img");
  await expect(poster).toHaveAttribute("alt", /final rank #1,234 on 8,893 trophies/);
  await page.getByRole("button", { name: "Copy link" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Link copied" })).toBeVisible();
  const before = await poster.getAttribute("src");

  await page.evaluate(() => {
    const load = document.fonts.load.bind(document.fonts);
    const held: (() => void)[] = [];
    document.fonts.load = (...font) =>
      new Promise((resolve) => {
        held.push(() => resolve(load(...font)));
        Object.assign(window, { finishPoster: () => held.forEach((go) => go()) });
      });
  });
  const waitsFor = async (seasonId: string, rank: RegExp) => {
    await page.evaluate(() => Reflect.deleteProperty(window, "finishPoster"));
    await season.selectOption(seasonId);
    await expect(page.getByText(rank)).toBeVisible();
    await expect(poster).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Download image" })).toBeDisabled();
    await expect(page.getByText("Link copied")).toHaveCount(0);
    await page.waitForFunction(() => "finishPoster" in window);
  };
  const finish = () =>
    page.evaluate(() =>
      (window as unknown as { finishPoster: () => void }).finishPoster(),
    );
  await waitsFor(JUNE.seasonId, /^#88\s*official final rank$/);
  await waitsFor(SEASON, /^#1,234\s*official final rank$/);
  await finish();
  await expect(poster).toHaveJSProperty("naturalWidth", 1080);
  await waitsFor(JUNE.seasonId, /^#88\s*official final rank$/);
  await finish();
  await expect(poster).toHaveAttribute("alt", /final rank #88 on 6,001 trophies/);
  expect(await poster.getAttribute("src")).not.toBe(before);
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download image" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("clash-lens-wrapped-2PP-2026-07-13.png");
  await page.getByRole("button", { name: "Copy link" }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toMatch(
    new RegExp(`/players/%232PP/wrapped\\?season=${JUNE.seasonId}$`),
  );
});

test("a retired Season tells a shorter story", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const wrapped = finished();
  await openWrapped(page, {
    ...wrapped,
    story: { ...wrapped.story!, detail: null, armies: null },
  });
  await expect(page.locator(".wr-segment")).toHaveCount(6);
  await page.getByRole("button", { name: "Skip to poster" }).click();
  await expect(slide(page)).toHaveAttribute("aria-label", "6 of 6: Your Legend Persona");
  await expect(slide(page)).toContainText(
    "Attack times, armies and opponents are no longer kept for this Season.",
  );
});

test("the poster shows in a browser that is never idle, downloads as a PNG and its link copies", async ({
  page,
  context,
}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.addInitScript(() => {
    HTMLCanvasElement.prototype.toBlob = () => {};
  });
  await openWrapped(page, finished());
  await page.getByRole("button", { name: "Skip to poster" }).click();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download image" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("clash-lens-wrapped-2PP-2026-08-10.png");
  const bytes = await readFile((await download.path())!);
  expect([...bytes.subarray(0, 8)]).toEqual([137, 80, 78, 71, 13, 10, 26, 10]);
  expect([bytes.readUInt32BE(16), bytes.readUInt32BE(20)]).toEqual([1080, 1440]);
  const shown = await page
    .locator(".wr-poster-frame img")
    .evaluate(async (image: HTMLImageElement) => [
      ...new Uint8Array(await (await fetch(image.src)).arrayBuffer()),
    ]);
  expect(shown).toEqual([...bytes]);

  await page.getByRole("button", { name: "Copy link" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Link copied" })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toMatch(
    new RegExp(`/players/%232PP/wrapped\\?season=${SEASON}$`),
  );
});

test("Wrapped waits for the official final rank instead of drawing cards", async ({
  page,
}) => {
  await openWrapped(page, waiting());
  await expect(page.locator(".wr-empty h1")).toHaveText("Season Wrapped isn't ready yet");
  await expect(page.locator(".wr-empty")).toContainText(
    "Waiting for your official final rank from Clash of Clans.",
  );
  await expect(page.locator(".wr-deck")).toHaveCount(0);
  await expect(page.getByText("Not published yet")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Download image" })).toHaveCount(0);
});

for (const [name, finalPlacement] of [
  ["shows", 1234],
  ["hides", null],
] as const) {
  test(`the player page ${name} the Wrapped link by the official final rank`, async ({
    page,
  }) => {
    const saved = await savedData(page, PLAYER);
    const season: SummarizedSeasonRef = {
      seasonId: SEASON,
      seasonStart: "2026-07-13T05:00:00+00:00",
      seasonEnd: "2026-08-10T05:00:00+00:00",
      lastDayStart: "2026-08-09T05:00:00+00:00",
      dayCount: 28,
      coverageState: "complete",
      daysObserved: 28,
      daysMissing: 0,
      source: "tracked_summary",
      officialHistory: {
        observedAt: "2026-08-10T12:00:00Z",
        eodTrophies: 5500,
        finalPlacement,
      },
    };
    Object.assign(saved["routes/player"]!.data!, {
      seasons: [season],
      wrappedAtMs: ENDED + 86_400_000,
    });
    await openWith(page, PLAYER, saved);
    await expect(
      page.getByRole("heading", { name: "Synthetic Clasher 001" }).first(),
    ).toBeVisible();
    const link = page.getByRole("link", { name: /Season Wrapped/ });
    if (finalPlacement === null) {
      await expect(link).toHaveCount(0);
    } else {
      await expect(link).toHaveAttribute("href", `${PATH}?season=${SEASON}`);
    }
  });
}
