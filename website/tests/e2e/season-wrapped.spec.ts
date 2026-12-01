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
    await expect(page.getByText("Official final rank").first()).toBeVisible();
  } else {
    await expect(page.locator(".wr-empty h1")).toHaveText(
      data.wrapped?.waiting.length
        ? "Season Wrapped isn't ready yet"
        : data.wrapped
          ? "No Season Wrapped yet"
          : /not found|could not load/,
    );
    await expect(page.locator(".wr-headline")).toHaveCount(0);
  }
  await expect(page.getByText("Not published yet")).toHaveCount(0);
  await expectNoSeriousAccessibilityViolations(page);
  expectNoPageErrors(errors);
});

for (const scheme of ["light", "dark"] as const) {
  test(`a finished Season draws every card in the ${scheme} theme on a phone`, async ({
    page,
  }) => {
    const errors = trackPageErrors(page);
    await page.emulateMedia({ colorScheme: scheme });
    await page.setViewportSize({ width: 375, height: 800 });
    await openWith(page, PATH, (data) => {
      data.wrapped = mapWrapped(wrappedPayload(), "#2PP");
    });
    await expect(page.locator("html")).toHaveAttribute("data-theme", scheme);
    for (const kicker of [
      "Where you finished",
      "Your 28 days",
      "Offense",
      "Defense",
      "When you attack",
      "Signature army",
      "Biggest moments",
    ])
      await expect(page.locator(".wr-kicker", { hasText: kicker }).first()).toBeVisible();
    await expect(page.locator(".wr-finals")).toContainText("#1,234");
    await expect(page.locator(".wr-persona")).toContainText("Brick Wall");
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
    await expectNoSeriousAccessibilityViolations(page);
    expectNoPageErrors(errors);
  });
}

test("the poster downloads as a PNG and its link copies", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await openWith(page, PATH, (data) => {
    data.wrapped = mapWrapped(wrappedPayload(), "#2PP");
  });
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
  await expect(page.getByRole("status")).toHaveText("Link copied");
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
  await expect(page.locator(".wr-headline")).toHaveCount(0);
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
