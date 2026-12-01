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

const PATH = "/players/%232PP/wrapped";
const SEASON = "1783918800";
const ENDED = Date.parse("2026-08-10T05:00:00Z");

type Saved = Record<string, { data?: Record<string, unknown> }>;

async function savedData(page: Page, path: string) {
  const response = await page.request.get(`${path}.data`);
  expect(response.ok()).toBe(true);
  return decodePageData<Saved>(await response.text());
}

/** Opens `path` in the browser with its own page data edited by `edit`. */
async function openWith(
  page: Page,
  path: string,
  edit: (data: Record<string, unknown>) => void,
) {
  const saved = await savedData(page, path);
  const route = Object.entries(saved).find(([key]) => key !== "root")![1];
  edit(route.data!);
  await page.route(`**${path}.data*`, (request) =>
    request.fulfill({ contentType: "text/x-script", body: encodePageData(saved) }),
  );
  await page.goto("/blog");
  await page.evaluate((path) => {
    history.pushState(null, "", path);
    dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

function waiting(): Wrapped {
  const wrapped = mapWrapped(wrappedPayload(), "#2PP");
  return { ...wrapped, waiting: wrapped.seasons, seasons: [], story: null };
}

test("the stack's own Wrapped page matches what Python says", async ({ page }) => {
  const errors = trackPageErrors(page);
  const saved = await savedData(page, PATH);
  const data = saved["routes/player-wrapped"]?.data as { wrapped: Wrapped | null };
  await page.goto(PATH);
  if (data.wrapped?.story) {
    await expect(page.locator(".wr-deck")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Start your Wrapped →" }),
    ).toBeVisible();
  } else {
    await expect(page.locator(".wr-empty h1")).toHaveText(
      data.wrapped?.waiting.length
        ? "Season Wrapped isn't ready yet"
        : data.wrapped
          ? "No Season Wrapped yet"
          : /not found|could not load/,
    );
    await expect(page.locator(".wr-deck")).toHaveCount(0);
  }
  await expect(page.getByText("Not published yet")).toHaveCount(0);
  await expectNoSeriousAccessibilityViolations(page);
  expectNoPageErrors(errors);
});

const slide = (page: Page) => page.locator(".wr-slide");

for (const scheme of ["light", "dark"] as const) {
  test(`every slide of the story reads clearly in the ${scheme} theme on a phone`, async ({
    page,
  }) => {
    const errors = trackPageErrors(page);
    // The reveal animations are off so each slide is checked as it rests.
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
    await page.setViewportSize({ width: 375, height: 800 });
    await openWith(page, PATH, (data) => {
      data.wrapped = mapWrapped(wrappedPayload(), "#2PP");
    });
    await expect(page.locator("html")).toHaveAttribute("data-theme", scheme);
    // The story is the whole page: no site header or footer around it.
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
      "Biggest scalp",
      "Your Legend Persona",
    ];
    for (const [index, title] of titles.entries()) {
      await expect(slide(page)).toHaveAttribute(
        "aria-label",
        `${index + 1} of 9: ${title}`,
      );
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, title).toBeLessThanOrEqual(0);
      await expectNoSeriousAccessibilityViolations(page);
      await page.keyboard.press("ArrowRight");
    }
    await expect(slide(page)).toContainText("Brick Wall");
    await expect(slide(page)).toContainText("#1,234");
    expectNoPageErrors(errors);
  });
}

test("the story moves by tap, key, swipe, progress bar and skip", async ({ page }) => {
  const errors = trackPageErrors(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 390, height: 844 });
  await openWith(page, PATH, (data) => {
    data.wrapped = mapWrapped(wrappedPayload(), "#2PP");
  });
  const at = (number: number) =>
    expect(slide(page)).toHaveAttribute("aria-label", new RegExp(`^${number} of 9:`));
  await at(1);
  await page.getByRole("button", { name: "Start your Wrapped →" }).click();
  await at(2);
  await expect(slide(page)).toContainText("Your highest place on the Clash Lens board");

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

  await page.getByRole("button", { name: "Slide 6 of 9: Signature army" }).click();
  await at(6);
  await expect(slide(page)).toContainText("Revenge Thrower");

  await page.getByRole("button", { name: "Skip to poster" }).click();
  await at(9);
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

test("a retired Season tells a shorter story", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openWith(page, PATH, (data) => {
    const wrapped = mapWrapped(wrappedPayload(), "#2PP");
    data.wrapped = {
      ...wrapped,
      story: { ...wrapped.story!, detail: null, armies: null },
    };
  });
  await expect(page.locator(".wr-segment")).toHaveCount(6);
  await page.getByRole("button", { name: "Skip to poster" }).click();
  await expect(slide(page)).toHaveAttribute("aria-label", "6 of 6: Your Legend Persona");
  await expect(slide(page)).toContainText(
    "Attack times, armies and opponents are no longer kept for this Season.",
  );
});

test("the poster downloads as a PNG and its link copies", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await openWith(page, PATH, (data) => {
    data.wrapped = mapWrapped(wrappedPayload(), "#2PP");
  });
  await page.getByRole("button", { name: "Skip to poster" }).click();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download image (PNG)" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("clash-lens-wrapped-2PP-2026-08-10.png");
  const bytes = await readFile((await download.path())!);
  expect([...bytes.subarray(0, 8)]).toEqual([137, 80, 78, 71, 13, 10, 26, 10]);
  // 1080 by 1350, read from the PNG header.
  expect([bytes.readUInt32BE(16), bytes.readUInt32BE(20)]).toEqual([1080, 1350]);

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
  await openWith(page, PATH, (data) => {
    data.wrapped = waiting();
  });
  await expect(page.locator(".wr-empty h1")).toHaveText("Season Wrapped isn't ready yet");
  await expect(page.locator(".wr-empty")).toContainText(
    "Waiting for your official final rank from Clash of Clans.",
  );
  await expect(page.locator(".wr-deck")).toHaveCount(0);
  await expect(page.getByText("Not published yet")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Download image (PNG)" })).toHaveCount(0);
});

for (const [name, finalPlacement] of [
  ["shows", 1234],
  ["hides", null],
] as const) {
  test(`the player page ${name} the Wrapped link by the official final rank`, async ({
    page,
  }) => {
    await openWith(page, "/players/%232PP", (data) => {
      const finished: SummarizedSeasonRef = {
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
      data.seasons = [finished];
      data.loadedAtMs = ENDED + 86_400_000;
    });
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
