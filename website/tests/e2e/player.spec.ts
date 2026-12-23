import { randomUUID } from "node:crypto";
import {
  expect,
  test,
  type APIRequestContext,
  type Page,
  type Request,
} from "@playwright/test";
import {
  decodePageData,
  encodePageData,
  pagePlayer,
  withServerData,
  withServerAge,
} from "./helpers/player-page";
import type { RankedBattleEvent, RankedDaySummary } from "../../app/lib/contracts";
import { ensureAccount, signIn } from "./helpers/account";
import { openWorstCasePlayer, refuseRefreshes } from "./helpers/worst-case-player";
import {
  WORST_SEASON_SUMMARY,
  WORST_SEASONS,
  worstCasePlayer,
} from "../fixtures/player-worst-case";

function refreshSubmitted(page: Page) {
  return page.waitForResponse(
    (response) =>
      response.request().method() === "POST" &&
      response.url().includes("/resources/players/"),
  );
}
for (const ageSeconds of [30, 60, 61, 120]) {
  test(`profile visit refreshes once only when the server says its saved check is older than 60 seconds (${ageSeconds}s)`, async ({
    page,
    browser,
    baseURL,
  }) => {
    // Reuse one saved document so background collection cannot move the boundary.
    // Reading it without JavaScript must not initiate a Refresh.
    const savedContext = await browser.newContext({ javaScriptEnabled: false, baseURL });
    let html: Buffer;
    let observedAt: string;
    try {
      const savedPage = await savedContext.newPage();
      const response = await savedPage.goto("/players/%232PP");
      html = await response!.body();
      observedAt = (await savedPage.locator(".player-updated").getAttribute("datetime"))!;
    } finally {
      await savedContext.close();
    }
    const automaticCount = ageSeconds > 60 ? 1 : 0;
    const served = await withServerAge(html.toString(), ageSeconds);
    await page.route("**/players/%232PP", (route) =>
      route.fulfill({ contentType: "text/html", body: served }),
    );
    // The browser clock disagrees with the server, which must decide. Shift
    // Date.now directly: Playwright's clock also hides reload navigation timing.
    await page.addInitScript(
      (offset) => {
        const now = Date.now;
        Date.now = () => now() + offset;
      },
      Date.parse(observedAt) + (automaticCount ? 0 : 3_600_000) - Date.now(),
    );
    // Exercise the existing refusal display without spending the shared allowance.
    const submissions = await refuseRefreshes(page);

    const automatic = automaticCount ? refreshSubmitted(page) : null;
    await page.goto("/players/%232PP");
    await automatic;
    const refusal = page
      .getByRole("alert")
      .filter({ hasText: "Check the submitted value" });
    if (automaticCount) await expect(refusal).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(submissions).toHaveLength(automaticCount);
    await expect(page.locator(".player-updated")).toHaveAttribute("datetime", observedAt);
    await expect(page.getByText("Current trophies", { exact: true })).toBeVisible();

    // The rejected automatic request has re-rendered the page. Manual Refresh
    // must still submit the same valid form, without another automatic attempt.
    const manual = refreshSubmitted(page);
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await manual;
    await expect(refusal).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(submissions).toHaveLength(automaticCount + 1);
    const key = await page.locator('input[name="idempotencyKey"]').inputValue();
    for (const submission of submissions) {
      expect(new URLSearchParams(submission).get("idempotencyKey")).toBe(key);
    }
    if (automaticCount)
      expect(new URLSearchParams(submissions[0]).get("trigger")).toBe("automatic");
    expect(new URLSearchParams(submissions.at(-1)).get("trigger")).toBeNull();

    // A full reload retains its existing unconditional Refresh behavior, and
    // stale data must not add a second request on top of it.
    const reloaded = refreshSubmitted(page);
    await page.reload();
    await reloaded;
    await expect(refusal).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(submissions).toHaveLength(automaticCount + 2);
    expect(new URLSearchParams(submissions.at(-1)).get("trigger")).toBeNull();
  });
}

test("a skipped automatic refresh leaves saved data and its time without an alert", async ({
  page,
  request,
}) => {
  const saved = await request.get("/players/%232PP");
  const savedHtml = await saved.text();
  await page.route("**/players/%232PP", async (route) =>
    route.fulfill({
      contentType: "text/html",
      body: await withServerAge(savedHtml, 120),
    }),
  );
  let submissions = 0;
  await page.route("**/resources/players/*/refresh*", (route) => {
    submissions++;
    expect(route.request().method()).toBe("POST");
    expect(new URLSearchParams(route.request().postData() ?? "").get("trigger")).toBe(
      "automatic",
    );
    return route.fulfill({
      status: 200,
      contentType: "text/x-script",
      headers: { "X-Remix-Response": "yes" },
      body: encodePageData({ data: null }),
    });
  });
  const automatic = refreshSubmitted(page);
  await page.goto("/players/%232PP");
  await automatic;
  await page.waitForLoadState("networkidle");
  expect(submissions).toBe(1);
  await expect(
    page.getByRole("heading", { name: "Synthetic Clasher 001" }),
  ).toBeVisible();
  await expect(page.getByText("Current trophies", { exact: true })).toBeVisible();
  const updated = page.locator(".player-updated");
  await expect(updated).toBeVisible();
  expect(Date.parse((await updated.getAttribute("datetime"))!)).not.toBeNaN();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Player refresh" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Refresh", exact: true })).toBeEnabled();
  await expect(page.getByRole("region", { name: "Save player" })).toHaveCount(0);
});

test("a battle processed shortly after a completed Refresh reaches the open page", async ({
  page,
  browser,
  baseURL,
}) => {
  test.setTimeout(120_000);
  let html = "";
  let observedAt = "";
  let savedData = "";
  let dataType = "";
  // A fresh stack's worker may not have saved this player's current Legend day yet.
  await expect(async () => {
    const savedContext = await browser.newContext({ javaScriptEnabled: false, baseURL });
    try {
      const savedPage = await savedContext.newPage();
      const response = await savedPage.goto("/players/%232PP");
      html = await response!.text();
      observedAt = (await savedPage.locator(".player-updated").getAttribute("datetime"))!;
      const dataResponse = await savedContext.request.get("/players/%232PP.data");
      savedData = await dataResponse.text();
      dataType = dataResponse.headers()["content-type"];
    } finally {
      await savedContext.close();
    }
    expect(savedData).toContain(observedAt);
    pagePlayer(decodePageData(savedData));
  }).toPass({ timeout: 90_000, intervals: [1000] });
  const earlierAt = new Date(Date.parse(observedAt) - 1).toISOString();

  // The fake Clash API dates its battles to the previous Legend day, so publish
  // an attack in the current one. The page shows one entry per Legend day,
  // which may come from the season log rather than currentDay.
  const processed = decodePageData(savedData);
  const player = pagePlayer(processed);
  const attack: RankedBattleEvent = {
    battleId: "catch-up-attack",
    battleTimestamp: new Date().toISOString(),
    opponent: { tag: "#PYLQ", name: "Catch-up Clasher" },
    destructionPercentage: 100,
    stars: 3,
    trophyChange: 40,
    perspectiveDisagreement: false,
  };
  for (const day of new Set([
    player.currentDay!,
    ...player.recentDays,
    ...player.seasonDays,
    ...player.historyDays,
  ])) {
    if (day.start === player.currentDay!.start) day.offenseEvents.unshift(attack);
  }
  const processedData = encodePageData(processed);
  const attacks = page.locator(".battle-row-attack", { hasText: "Catch-up Clasher" });

  // Before processing, page reads return the earlier check. Completion carries
  // the processed profile without its battles; only later reads include them.
  // The Refresh itself is faked, so it spends none of the shared allowance.
  const work = {
    kind: "refresh-work",
    workId: randomUUID(),
    tag: player.tag,
    state: "queued",
    progressPercent: 0,
    message: "Queued.",
    publishedAt: null,
  };
  let completed = false;
  let readsAfterCompletion = 0;
  await page.route("**/players/%232PP", async (route) =>
    route.fulfill({
      contentType: "text/html",
      body: await withServerAge(html.replaceAll(observedAt, earlierAt), 120),
    }),
  );
  await page.route("**/players/%232PP.data*", (route) => {
    const published = completed && readsAfterCompletion++ > 0;
    return route.fulfill({
      contentType: dataType,
      body: published ? processedData : savedData.replaceAll(observedAt, earlierAt),
    });
  });
  await page.route("**/resources/players/*/refresh*", (route) => {
    if (route.request().method() === "POST") {
      return route.fulfill({
        status: 202,
        contentType: "text/x-script",
        headers: { "X-Remix-Response": "yes" },
        body: encodePageData({ data: work }),
      });
    }
    completed = true;
    return route.fulfill({
      json: {
        ...work,
        kind: "refresh-status",
        state: "complete",
        progressPercent: 100,
        message: "Complete.",
        publishedAt: observedAt,
        player: {
          ...player,
          currentDay: null,
          recentDays: [],
          seasonDays: [],
          historyDays: [],
        },
      },
    });
  });

  await page.goto("/players/%232PP");
  await expect(page.locator(".player-updated")).toHaveAttribute("datetime", earlierAt);
  await expect(attacks).toHaveCount(0);
  await expect.poll(() => readsAfterCompletion, { timeout: 30_000 }).toBeGreaterThan(1);
  await expect(page.locator(".player-updated")).toHaveAttribute("datetime", observedAt);
  await expect(attacks).not.toHaveCount(0);
});

test("player page canonicalizes the tag and shows collected profile data", async ({
  page,
}) => {
  await refuseRefreshes(page);
  await page.goto("/players/%232pp");

  await expect(page).toHaveURL(/\/players\/%232PP$/);
  await expect(
    page.getByRole("heading", { name: "Synthetic Clasher 001" }),
  ).toBeVisible();
  await expect(page.getByText("#2PP", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Daily Legend log", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Current trophies", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Refresh", exact: true })).toBeVisible();
});

test("battle stats fit at iPhone width", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await refuseRefreshes(page);
  await page.goto("/players/%232PP");
  const stats = page.getByRole("region", { name: "Season summary" });
  await expect(stats.getByText("Hit rate", { exact: true })).toBeVisible();
  await stats.getByText("Stars and averages").click();
  await expect(stats.getByRole("rowheader", { name: "Defenses" })).toBeVisible();
  await expect(stats.getByText("Per defense", { exact: true })).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    ),
  ).toBe(0);
});

// Nothing may widen the page, and every visible control must take a tap at its
// own center. Safari once let full-row link overlays cover other controls.
async function expectUsableLayout(page: Page) {
  const problems = await page.locator("main").evaluate((main) => {
    const found: string[] = [];
    const { scrollWidth, clientWidth } = document.documentElement;
    if (scrollWidth > clientWidth)
      found.push(`page is ${scrollWidth - clientWidth}px too wide`);
    for (const control of main.querySelectorAll("a, button, summary")) {
      if (!control.checkVisibility()) continue;
      control.scrollIntoView({ block: "center", inline: "nearest" });
      const box = control.getBoundingClientRect();
      const hit = document.elementFromPoint(
        box.x + box.width / 2,
        box.y + box.height / 2,
      );
      if (!hit || !control.contains(hit))
        found.push(
          `"${control.textContent?.trim()}" is covered by ${hit?.outerHTML.slice(0, 80)}`,
        );
    }
    return found;
  });
  expect(problems).toEqual([]);
}

test("player page holds worst-case player data on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await refuseRefreshes(page);
  const automatic = refreshSubmitted(page);
  await openWorstCasePlayer(page);
  await automatic;
  const seasonMenu = page.getByRole("combobox", { name: "Season", exact: true });
  await seasonMenu.selectOption({ index: 1 });
  const finish = page.locator(".season-summary");
  await expect(finish.getByText("6,498", { exact: true })).toBeVisible();
  // The rank as a Clasher reads it, with any text the stylesheet draws first.
  const shownRank = () =>
    finish
      .locator(".season-summary-headline dd")
      .first()
      .evaluate(
        (dd) =>
          getComputedStyle(dd, "::before").content.replace(/^none$|^normal$|"/g, "") +
          dd.textContent,
      );
  await expect.poll(shownRank).toBe("#13,204");
  await finish.getByText("Stars and averages").click();
  await expect(page.getByText("Stars unknown for 1 attack.")).toBeVisible();
  await expectUsableLayout(page);

  await seasonMenu.selectOption("");
  await expect(page.getByRole("heading", { name: "xXDragonSlayerX" })).toBeVisible();
  // Words take no "#".
  await expect.poll(shownRank).toBe("Not ranked yet");
  await expect(page.getByText("Count unknown", { exact: true })).toHaveCount(2);
  await expect(page.locator(".log-day strong", { hasText: "−1,288" })).toBeVisible();
  await expect(page.getByText("1,284 days ago", { exact: true })).toBeVisible();
  // A nameless opponent shows its tag once, as the name.
  const nameless = page.locator(".battle-row-attack").nth(8);
  await expect(nameless.locator(".battle-name")).toHaveText("#P0Y");
  await expect(nameless.locator(".player-tag")).toHaveCount(0);
  for (const size of [
    { width: 320, height: 568 },
    { width: 750, height: 342 },
    { width: 1280, height: 900 },
  ]) {
    await page.setViewportSize(size);
    await expectUsableLayout(page);
  }
});

for (const viewport of [
  { width: 390, height: 844 },
  { width: 1280, height: 900 },
]) {
  test(`today's Legend day sits first in the log, folded, at ${viewport.width}px`, async ({
    browser,
  }) => {
    const phone = viewport.width < 600;
    const context = await browser.newContext({ viewport, hasTouch: phone });
    try {
      const page = await context.newPage();
      await refuseRefreshes(page);
      await openWorstCasePlayer(page);
      const summary = page.getByRole("region", { name: "Season summary" });
      const log = page.getByRole("region", { name: "Daily Legend log" });
      const today = log.locator("details.log-day").first();
      await expect(today.locator(".log-live")).toBeVisible();
      const below = async (upper: typeof today, lower: typeof today) => {
        const [a, b] = [await upper.boundingBox(), await lower.boundingBox()];
        expect(b!.y).toBeGreaterThanOrEqual(a!.y + a!.height);
      };
      await below(summary, log.getByRole("heading", { name: "Daily Legend log" }));
      await below(log.getByRole("heading", { name: "Daily Legend log" }), today);
      await below(today, log.locator("details.log-day").nth(1));

      await expect(today).not.toHaveAttribute("open");
      const header = today.locator("summary.log-row");
      expect((await header.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await (phone ? header.tap() : header.click());
      await expect(today).toHaveAttribute("open");
      await expect(today.locator(".battle-side-attack")).toBeVisible();
      await (phone ? header.tap() : header.click());
      await expect(today).not.toHaveAttribute("open");
    } finally {
      await context.close();
    }
  });
}

test("an opponent's Legend day opens in the page at the battle, and Back returns", async ({
  page,
}) => {
  await refuseRefreshes(page);
  await openWorstCasePlayer(page);
  await expect(page.getByRole("heading", { name: "xXDragonSlayerX" })).toBeVisible();
  // Today's day starts folded; the whole battle line opens it, their log inside.
  await page.locator("details.log-day").first().locator("summary.log-row").click();
  const row = page.locator(".battle-row").first();
  await row.locator(".battle-toggle").click();
  const link = row.locator(".battle-link");
  const href = (await link.getAttribute("href"))!;
  const target = new URL(href, page.url());
  const opponent = decodeURIComponent(target.pathname.split("/").pop()!);
  // The opponent's page data: the same worst-case days, so the battle is there.
  const saved = await page.request.get("/players/%232PP.data");
  const decoded = decodePageData(await saved.text());
  const data = Object.values(decoded).find((route) => route.data?.player)!.data!;
  Object.assign(data, {
    player: worstCasePlayer(opponent, Date.parse("2026-10-10T12:00:00Z")),
    seasons: WORST_SEASONS,
  });
  const opponentData = encodePageData(decoded);
  await page.route(`**${target.pathname}.data*`, (route) =>
    route.fulfill({ contentType: saved.headers()["content-type"], body: opponentData }),
  );
  const documents: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "document") documents.push(request.url());
  });

  await link.click();
  await expect(page).toHaveURL(target.href);
  const battle = page.locator(`[id="${decodeURIComponent(target.hash.slice(1))}"]`);
  await expect(battle).toHaveClass(/battle-arrival/);
  await expect(battle).toBeInViewport();
  await page.goBack();
  await expect(page).toHaveURL(/\/players\/%232PP$/);
  await page.locator("details.log-day").first().locator("summary.log-row").click();
  await row.locator(".battle-toggle").click();
  await expect(link).toHaveAttribute("href", href);
  // Both moves stayed in the open page: no page was downloaded again.
  expect(documents).toEqual([]);
});

test("one army looks the same in every battle at iPhone width", async ({ browser }) => {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
  });
  try {
    const page = await context.newPage();
    await refuseRefreshes(page);
    // One Clasher's attacks 3 minutes apart on 26 Oct 2026: the same army, saved
    // with its troops and spells in different orders.
    const codes = [
      "h1p9e17_48-2m1p16e4_34-6p17e49_43-7p4e53_52i1x63-1x76d1x70-1x98" +
        "u3x1-1x76-8x8-1x188-5x65-3x57s1x9-1x2-3x10-3x120-2x5",
      "h1p9e17_48-2m1p16e4_34-6p17e49_43-7p4e53_52i1x63-1x76d1x70-1x98" +
        "u3x1-3x57-1x76-8x8-1x188-5x65s3x10-1x9-3x120-1x2-2x5",
    ];
    await openWorstCasePlayer(page, undefined, (player) => {
      for (const day of [player.currentDay!, ...player.recentDays])
        day.offenseEvents
          .filter((event) => event.armyShareCode)
          .forEach((event, index) => (event.armyShareCode = codes[index % 2]));
    });
    const log = page.getByRole("region", { name: "Daily Legend log" });
    const day = log.locator("details.log-day").first();
    await expect(day.locator(".log-live")).toBeVisible();
    await day.locator("summary.log-row").tap();
    const attacks = day.getByRole("region", { name: "Attacks" });
    const show = attacks.getByRole("button", { name: "Show army" });
    await expect(show).toHaveCount(3);
    while (await show.count()) await show.first().tap();
    const armies = attacks.locator(".army-portraits");
    await expect(armies).toHaveCount(3);
    const rows = await armies.evaluateAll((all) =>
      all.map((army) =>
        [...army.querySelectorAll(".army-unit")].map((unit) =>
          unit.getAttribute("title"),
        ),
      ),
    );
    expect(rows[0]).toHaveLength(31);
    expect(rows[1]).toEqual(rows[0]);
    expect(rows[2]).toEqual(rows[0]);
    // Copy army still copies each battle's army exactly as it was saved.
    const links = attacks.getByRole("link", { name: /^Copy army/ });
    for (const [index, code] of [codes[0], codes[1], codes[0]].entries())
      await expect(links.nth(index)).toHaveAttribute("href", new RegExp(`army=${code}$`));
  } finally {
    await context.close();
  }
});

// React leaves a folded day's battles as the server sent them while the page
// starts up, and draws them itself once the day opens or a Refresh changes them.
test("a folded Legend day keeps every battle as the page starts and after a Refresh", async ({
  browser,
}) => {
  test.setTimeout(120_000);
  const battles = "details.log-day:not([open]) .battle-row[id]";
  const noScript = await browser.newContext({ javaScriptEnabled: false });
  let sent: string[] = [];
  try {
    const page = await noScript.newPage();
    // On a fresh stack the worker may not have saved the previous day's
    // battle yet; it waits its turn behind other Reset and live work.
    await expect(async () => {
      await page.goto("/players/%232PP");
      sent = await page.locator(battles).evaluateAll((rows) => rows.map((row) => row.id));
      expect(sent.length).toBeGreaterThan(0);
    }).toPass({ timeout: 90_000, intervals: [1000] });
  } finally {
    await noScript.close();
  }
  // Times change from UTC to the browser's own zone once the page has started.
  const context = await browser.newContext({ timezoneId: "Asia/Tokyo" });
  try {
    const page = await context.newPage();
    await refuseRefreshes(page);
    await page.goto("/players/%232PP");
    await expect(page.locator("time.local-time").first()).not.toContainText("UTC");
    expect(
      await page.locator(battles).evaluateAll((rows) => rows.map((row) => row.id)),
    ).toEqual(sent);

    // A Refresh adds an attack to the first folded day with battles: today on Day 1.
    const first = page.locator(battles).first();
    const id = await first.evaluate((row) => row.closest(".log-day")!.id);
    const saved = await page.request.get("/players/%232PP.data");
    const later = decodePageData(await saved.text());
    const player = pagePlayer(later);
    const days = [
      player.currentDay!,
      ...player.recentDays,
      ...player.seasonDays,
      ...player.historyDays,
    ];
    for (const day of new Set(days)) {
      if (id !== `legend-day-${day.start.slice(0, 10)}`) continue;
      day.offenseEvents.unshift({
        battleId: "after-refresh",
        battleTimestamp: new Date().toISOString(),
        opponent: { tag: "#PYLR", name: "After Refresh" },
        destructionPercentage: 100,
        stars: 3,
        trophyChange: 40,
        perspectiveDisagreement: false,
      });
    }
    await page.route("**/players/%232PP.data*", (route) =>
      route.fulfill({
        contentType: saved.headers()["content-type"],
        body: encodePageData(later),
      }),
    );
    const work = {
      kind: "refresh-work",
      workId: randomUUID(),
      tag: player.tag,
      state: "queued",
      progressPercent: 0,
      message: "Queued.",
      publishedAt: null,
    };
    await page.route("**/resources/players/*/refresh*", (route) =>
      route.request().method() === "POST"
        ? route.fulfill({
            status: 202,
            contentType: "text/x-script",
            headers: { "X-Remix-Response": "yes" },
            body: encodePageData({ data: work }),
          })
        : route.fulfill({
            json: {
              ...work,
              kind: "refresh-status",
              state: "complete",
              progressPercent: 100,
              message: "Complete.",
              publishedAt: new Date().toISOString(),
              player: {
                ...player,
                currentDay: null,
                recentDays: [],
                seasonDays: [],
                historyDays: [],
              },
            },
          }),
    );
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(
      page.locator("details.log-day:not([open]) .battle-row-attack", {
        hasText: "After Refresh",
      }),
    ).toHaveCount(1);

    const folded = page
      .locator("details.log-day:not([open])")
      .filter({
        has: page.getByRole("button", { name: "Show army", includeHidden: true }),
      })
      .first();
    const day = page.locator(`[id="${await folded.getAttribute("id")}"]`);
    await day.locator(":scope > summary.log-row").click();
    await day.getByRole("button", { name: "Show army" }).first().click();
    await expect(day.getByRole("button", { name: "Hide army" })).toBeVisible();
    await expect(day.locator(".battle-row[id]")).not.toHaveCount(0);
  } finally {
    await context.close();
  }
});

// Opens a battle link as a fresh page load, the way a Discord button does. The
// server's page shows `served`; every later read of the page data gets `later`.
// An ended Season's day reads its battles when it opens; any day not given
// here has none saved. Returns the days asked for, in order.
async function serveSavedDays(page: Page, days: Record<string, RankedDaySummary>) {
  const asked: string[] = [];
  await page.route("**/resources/players/%232PP/days/*", (route) => {
    const day = new URL(route.request().url()).pathname.split("/").at(-1)!;
    asked.push(day);
    return route.fulfill({ json: { battles: savedDay(day, days[day]) } });
  });
  return asked;
}

function savedDay(day: string, saved: RankedDaySummary | undefined) {
  return {
    day,
    offenseEvents: saved?.offenseEvents ?? [],
    defenseEvents: saved?.defenseEvents ?? [],
    armyUnits: {},
  };
}

async function openBattleLink(
  page: Page,
  link: string,
  now: number,
  served: (saved: Record<string, unknown>) => void,
  later: (saved: Record<string, unknown>) => void,
) {
  await refuseRefreshes(page);
  await page.clock.install({ time: now });
  const url = new URL(link, "http://clashlens.test");
  const html = await (await page.request.get(`${url.pathname}${url.search}`)).text();
  // Only the given player data shows, whatever the local services answered.
  const clean = { error: null, seasonsError: null, lookupError: null };
  const document = await withServerData(html, (saved) =>
    served(Object.assign(saved, clean)),
  );
  const pageData = await page.request.get(`/players/%232PP.data${url.search}`);
  const decoded = decodePageData(await pageData.text());
  later(
    Object.assign(
      Object.values(decoded).find((route) => route.data && "player" in route.data)!.data!,
      clean,
    ),
  );
  const body = encodePageData(decoded);
  await page.route(
    (target) => target.pathname === "/players/%232PP",
    (route) => route.fulfill({ contentType: "text/html", body: document }),
  );
  await page.route("**/players/%232PP.data*", (route) =>
    route.fulfill({ contentType: pageData.headers()["content-type"], body }),
  );
  await page.goto(link);
}

for (const [device, size] of [
  ["phone", { width: 375, height: 812 }],
  ["desktop", { width: 1280, height: 900 }],
] as const) {
  for (const theme of ["light", "dark"] as const) {
    test.describe(`battle links on ${device} in ${theme}`, () => {
      test.beforeEach(async ({ page }) => {
        await page.setViewportSize(size);
        await page.addInitScript(
          (value) => localStorage.setItem("clashlens-theme", value),
          theme,
        );
      });

      test("a battle saved before its day updates is highlighted once it arrives", async ({
        page,
      }) => {
        const now = Date.parse("2026-10-10T12:00:00Z");
        const player = worstCasePlayer("#2PP", now);
        const battle = player.currentDay!.offenseEvents[0];
        const link = `/players/%232PP?day=2026-10-10#battle-${encodeURIComponent(battle.battleId)}`;
        const withoutBattle = {
          ...player,
          currentDay: {
            ...player.currentDay!,
            offenseEvents: player.currentDay!.offenseEvents.slice(1),
          },
        };
        withoutBattle.historyDays = player.historyDays.map((day) =>
          day.start === withoutBattle.currentDay.start ? withoutBattle.currentDay : day,
        );
        await openBattleLink(
          page,
          link,
          now,
          (saved) =>
            Object.assign(saved, { player: withoutBattle, seasons: WORST_SEASONS }),
          (saved) => Object.assign(saved, { player, seasons: WORST_SEASONS }),
        );
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        const waiting = page.getByRole("status").filter({
          hasText: "Still adding this battle to the Legend log.",
        });
        await expect(waiting).toBeVisible();
        await expectUsableLayout(page);
        // The page reads the player again within five seconds and finds the battle.
        const slot = page.locator(`[id="battle-${battle.battleId}"]`);
        await expect(slot).toHaveClass(/battle-arrival/, { timeout: 10_000 });
        await expect(slot).toBeInViewport();
        await expect(waiting).toHaveCount(0);
        await expect(page).toHaveURL(new URL(link, page.url()).href);

        // A card replaced as the highlight starts (Reset moving its day) is highlighted.
        await expect(slot).not.toHaveClass(/battle-arrival/);
        await page.evaluate((id) => {
          window.dispatchEvent(new Event("pageshow"));
          const card = document.getElementById(id)!;
          card.replaceWith(card.cloneNode(true));
        }, `battle-${battle.battleId}`);
        await expect(slot).toHaveClass(/battle-arrival/);
      });

      for (const side of ["defense", "attack"] as const) {
        test(`the Discord alert's View army opens that ${side} with its army showing`, async ({
          page,
        }) => {
          const now = Date.parse("2026-10-10T12:00:00Z");
          const player = worstCasePlayer("#2PP", now);
          const data = (saved: Record<string, unknown>) =>
            Object.assign(saved, { player, seasons: WORST_SEASONS });
          const { defenseEvents, offenseEvents } = player.currentDay!;
          const [battle] = side === "defense" ? defenseEvents : offenseEvents;
          battle.armyShareCode = "h0p9e14_32d1x53u2x58-1x97s2x2";
          const id = encodeURIComponent(battle.battleId);
          const row = page.locator(`[id="battle-${battle.battleId}"]`);
          await openBattleLink(
            page,
            `/players/%232PP?day=2026-10-10&army=${id}#battle-${id}`,
            now,
            data,
            data,
          );
          await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
          await expect(row).toHaveClass(/battle-arrival/);
          await expect(row.locator(".army-portraits")).toBeInViewport();
          await expect(row.getByRole("link", { name: /^Copy army/ })).toHaveAttribute(
            "href",
            new RegExp(`army=${battle.armyShareCode}$`),
          );
          await expect(page.locator(".army-portraits")).toHaveCount(1);
          await expectUsableLayout(page);
          await row.getByRole("button", { name: "Hide army" }).click();
          await expect(page.locator(".army-portraits")).toHaveCount(0);

          await page.goto(`/players/%232PP?day=2026-10-10#battle-${id}`);
          await expect(row).toHaveClass(/battle-arrival/);
          await expect(row.getByRole("button", { name: "Show army" })).toBeVisible();
          await expect(page.locator(".army-portraits")).toHaveCount(0);
        });
      }

      if (device === "phone")
        test("View army switches to a late first attack once", async ({ page }) => {
          const now = Date.parse("2026-10-10T12:00:00Z");
          const player = worstCasePlayer("#2PP", now);
          const attacked = player.currentDay!;
          const [battle] = attacked.offenseEvents;
          battle.armyShareCode = "h0p9e14_32d1x53u2x58-1x97s2x2";
          const currentDay = { ...attacked, offenseEvents: [] };
          const historyDays = player.historyDays.map((day) =>
            day.start === currentDay.start ? currentDay : day,
          );
          const id = encodeURIComponent(battle.battleId);
          await openBattleLink(
            page,
            `/players/%232PP?day=2026-10-10&army=${id}#battle-${id}`,
            now,
            (saved) =>
              Object.assign(saved, {
                player: { ...player, currentDay, historyDays },
                seasons: WORST_SEASONS,
              }),
            (saved) => Object.assign(saved, { player, seasons: WORST_SEASONS }),
          );
          const day = page.locator("#legend-day-2026-10-10");
          await expect(day.getByRole("radio", { name: /^Defenses/ })).toBeChecked();
          const row = page.locator(`[id="battle-${battle.battleId}"]`);
          await expect(row).toHaveClass(/battle-arrival/, { timeout: 10_000 });
          await expect(row.locator(".army-portraits")).toBeInViewport();
          await expectUsableLayout(page);
          await day.locator(".battle-switch label", { hasText: "Defenses" }).click();
          await expect(day.getByRole("region", { name: "Defenses" })).toBeVisible();
          await expect(row).toBeHidden();
        });

      test("a battle the page never gets is named, not silently missed", async ({
        page,
      }) => {
        const now = Date.parse("2026-10-10T12:00:00Z");
        const player = worstCasePlayer("#2PP", now);
        const data = (saved: Record<string, unknown>) =>
          Object.assign(saved, { player, seasons: WORST_SEASONS });
        await openBattleLink(
          page,
          "/players/%232PP?day=2026-10-10#battle-not-saved",
          now,
          data,
          data,
        );
        await expect(page.getByText("Still adding this battle")).toBeVisible();
        // The page stops checking after two minutes and says so.
        const missing = page
          .getByRole("status")
          .filter({ hasText: "This battle isn't on this page." });
        await expect
          .poll(
            async () => {
              await page.clock.runFor(60_000);
              return missing.count();
            },
            { timeout: 15_000 },
          )
          .toBe(1);
        await expectUsableLayout(page);
        await page.getByRole("button", { name: "Check again" }).click();
        await expect(page.getByText("Still adding this battle")).toBeVisible();

        // An older day's battle gets the same checks: a late report can still add it.
        await page.goto("/players/%232PP?day=2026-10-06#battle-not-saved");
        await expect(page.getByText("Still adding this battle")).toBeVisible();
      });

      test("a last-day battle linked after its Season ended opens in that Season", async ({
        page,
      }) => {
        // Just after the Reset that ended the Season on 30 Aug.
        const now = Date.parse("2026-08-30T06:00:00Z");
        const player = worstCasePlayer("#2PP", now);
        const lastDay = player.seasonDays[0];
        const battle = lastDay.defenseEvents[0];
        const link = `/players/%232PP?day=2026-08-29#battle-${encodeURIComponent(battle.battleId)}`;
        const ended = (saved: Record<string, unknown>) =>
          Object.assign(saved, {
            player,
            seasons: WORST_SEASONS,
            selectedSeason: WORST_SEASON_SUMMARY.seasonId,
            historical: { ...WORST_SEASON_SUMMARY, tag: "#2PP" },
            dayBattles: savedDay("2026-08-29", lastDay),
          });
        await serveSavedDays(page, { "2026-08-29": lastDay });
        await openBattleLink(page, link, now, ended, ended);
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        // The battle opens in its day of the Season, not in a section of its own.
        const day = page.locator("#legend-day-2026-08-29");
        const slot = day.locator(`[id="battle-${battle.battleId}"]`);
        await expect(slot).toHaveClass(/battle-arrival/);
        await expect(slot).toBeInViewport();
        await expect(page.getByRole("heading", { name: /^Battles on/ })).toHaveCount(0);
        await expect(page.locator('[aria-current="date"]')).toHaveCount(1);
        await expect(page.getByText("Daily Legend log")).toHaveCount(0);
        await expect(page).toHaveURL(new URL(link, page.url()).href);
        await expectUsableLayout(page);
      });

      test("an ended Season's day opens to its saved attacks and defenses", async ({
        page,
      }) => {
        const now = Date.parse("2026-08-30T06:00:00Z");
        const player = worstCasePlayer("#2PP", now);
        const lastDay = player.seasonDays[0];
        const ended = (saved: Record<string, unknown>) =>
          Object.assign(saved, {
            player,
            seasons: WORST_SEASONS,
            selectedSeason: WORST_SEASON_SUMMARY.seasonId,
            historical: { ...WORST_SEASON_SUMMARY, tag: "#2PP" },
          });
        const asked = await serveSavedDays(page, { "2026-08-29": lastDay });
        await openBattleLink(
          page,
          `/players/%232PP?season=${WORST_SEASON_SUMMARY.seasonId}`,
          now,
          ended,
          ended,
        );
        // A day's row, by the date it shows.
        const day = (date: string) =>
          page.locator("details.log-day").filter({
            has: page.locator("summary strong", {
              hasText: new RegExp(`^${date} 2026$`),
            }),
          });
        await expect(day("29 Aug")).toBeVisible();
        // The Season loads no day's battles until one opens.
        expect(asked).toEqual([]);

        await day("29 Aug").locator("summary").click();
        const battle = lastDay.offenseEvents[0] ?? lastDay.defenseEvents[0];
        await expect(
          day("29 Aug").locator(`[id="battle-${battle.battleId}"]`),
        ).toBeVisible();
        await expect(day("29 Aug").locator(".battle-row")).toHaveCount(
          lastDay.offenseEvents.length + lastDay.defenseEvents.length,
        );
        expect(asked).toEqual(["2026-08-29"]);
        await expectUsableLayout(page);

        await day("10 Aug").locator("summary").click();
        await expect(
          day("10 Aug").getByText("No attacks or defenses were saved for this day."),
        ).toBeVisible();
        expect(asked).toEqual(["2026-08-29", "2026-08-10"]);
        await expectUsableLayout(page);
      });
    });
  }
}

for (const status of [400, 429]) {
  test(`a Season switch shows that Season when the automatic refresh gets ${status}`, async ({
    page,
  }) => {
    let switchStarted!: () => void;
    const switching = new Promise<void>((resolve) => (switchStarted = resolve));
    await page.route("**/resources/players/*/refresh*", async (route) => {
      await switching;
      if (status === 400) return route.continue({ postData: "idempotencyKey=invalid" });
      return route.fulfill({
        status,
        contentType: "text/x-script",
        headers: { "X-Remix-Response": "yes" },
        body: encodePageData({
          data: { error: { code: "rate_limited", message: "Too many requests." } },
        }),
      });
    });
    // The refused refresh answers while the switch's first read is still
    // waiting, and that read is never answered. Only reading the page data
    // again for the chosen Season can show it.
    let seasonReads = 0;
    await openWorstCasePlayer(page, () => {
      if (seasonReads++ > 0) return true;
      switchStarted();
      return false;
    });
    const refused = refreshSubmitted(page);
    await page
      .getByRole("combobox", { name: "Season", exact: true })
      .selectOption({ index: 1 });
    expect((await refused).status()).toBe(status);
    await expect(page).toHaveURL(/\?season=/);
    await expect(
      page.locator(".season-summary").getByText("6,498", { exact: true }),
    ).toBeVisible();
  });
}

test("season navigation clears refresh state for the same player", async ({ page }) => {
  // Only the manual Refresh below is real, and it has an address of its own.
  await page.setExtraHTTPHeaders({ "CF-Connecting-IP": "203.0.113.204" });
  let manual = false;
  await refuseRefreshes(page, () => {
    const allowed = manual;
    manual = false;
    return allowed;
  });
  // Fake players have no ended Season with Clash Lens days to list, so the
  // past Season is opened by its address and left through the Season menu.
  await page.goto("/players/%232PP?season=1788757200");
  await page.waitForLoadState("networkidle");
  manual = true;
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  const refresh = page.getByRole("region", { name: "Player refresh" });
  await expect(refresh).toContainText(/Refreshing…|Updated\./);

  await page.getByRole("combobox", { name: "Season", exact: true }).selectOption("");
  await expect(page).toHaveURL(/\/players\/%232PP$/);
  await expect(refresh).toHaveCount(0);
});

test("Back after switching Seasons returns to Your watchlists in one step", async ({
  page,
}) => {
  await refuseRefreshes(page);
  await signIn(page, "3606");
  await ensureAccount(page, "lensseasons", "Lens Seasons");
  await page.goto("/account/watchlists");
  const group = page.locator(".group-card", { hasText: "War plan" });
  if ((await group.count()) === 0) {
    const newList = page.getByText("New watchlist", { exact: true });
    if (await newList.isVisible()) await newList.click();
    await page.getByLabel("Watchlist name").first().fill("War plan");
    await page.getByRole("button", { name: "Create watchlist" }).click();
  }
  const members = group.getByRole("list", { name: "Players in War plan" });
  if ((await members.filter({ hasText: "#2PP" }).count()) === 0) {
    await group.locator(".group-more > summary").click();
    await group.getByRole("link", { name: "Add player" }).click();
    await group.getByLabel("Player tag").fill("#2PP");
    await group.getByRole("button", { name: "Add", exact: true }).click();
  }
  const groupPlayer = members.getByRole("listitem").filter({ hasText: "#2PP" });
  await expect(groupPlayer).toBeVisible();

  // Give the saved player past Seasons to switch between.
  const html = await (await page.request.get("/players/%232PP")).text();
  const served = await withServerData(html, (saved) => {
    saved.seasons = WORST_SEASONS;
  });
  await page.route("**/players/%232PP", (route) =>
    route.fulfill({ contentType: "text/html", body: served }),
  );
  const saved = await page.request.get("/players/%232PP.data");
  const decoded = decodePageData(await saved.text());
  const data = Object.values(decoded).find((route) => route.data?.player)!.data!;
  Object.assign(data, { seasons: WORST_SEASONS });
  const current = encodePageData(decoded);
  Object.assign(data, {
    selectedSeason: WORST_SEASON_SUMMARY.seasonId,
    historical: { ...WORST_SEASON_SUMMARY, tag: "#2PP" },
  });
  const season = encodePageData(decoded);
  await page.route("**/players/%232PP.data*", (route) =>
    route.fulfill({
      contentType: saved.headers()["content-type"],
      body: new URL(route.request().url()).searchParams.has("season") ? season : current,
    }),
  );

  await groupPlayer.getByRole("link").first().click();
  await expect(page).toHaveURL(/\/players\/%232PP$/);
  const seasonMenu = page.getByRole("combobox", { name: "Season", exact: true });
  await seasonMenu.selectOption({ index: 1 });
  await expect(page).toHaveURL(/\/players\/%232PP\?season=/);
  await seasonMenu.selectOption("");
  await expect(page).toHaveURL(/\/players\/%232PP$/);

  await page.getByRole("link", { name: "Back to Your watchlists" }).click();
  await expect(page).toHaveURL(/\/account\/watchlists$/);
  await expect(page.getByRole("heading", { name: "Your watchlists" })).toBeVisible();
  // The groups list sits in the main menu, so it has no Back.
  await expect(page.locator(".back-link")).toHaveCount(0);
});

test("unknown tag starts anonymously, shows progress, and enters tracking", async ({
  page,
}) => {
  await refuseRefreshes(page);
  await page.goto("/?q=%23lqqp");
  await expect(page).toHaveURL(/\/players\/%23LQQP$/);
  await expect(page.getByRole("region", { name: "Player lookup" })).toContainText(
    "Checking this tag",
  );
  await expect(page.getByRole("button", { name: "Start tracking" })).toHaveCount(0);
  // Tracking shows in place, as the tracked page with current trophies; no
  // line pushes the page down to say so.
  await expect(page.getByText("Current trophies", { exact: true })).toBeVisible({
    timeout: 30_000,
  });
  await expect(
    page.getByRole("heading", { name: "Lookup eligible Clasher" }),
  ).toBeVisible();
  await expect(page.getByText("Now tracking in Legend I.", { exact: true })).toHaveCount(
    0,
  );
});

test("a real non-Legend player stays accessible without a full profile or name result", async ({
  page,
}) => {
  await page.goto("/players/%23LQQY");
  await expect(page.getByRole("region", { name: "Player lookup" })).toContainText(
    "not in Legend I",
    { timeout: 30_000 },
  );
  await expect(page.getByText("Current trophies", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Saved Legend history" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Refresh", exact: true })).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("region", { name: "Player lookup" })).toContainText(
    "not in Legend I",
  );
  await page.goto("/?q=Lookup%20ineligible%20Clasher");
  await expect(page.locator(".search-results")).not.toContainText("#LQQY");
});

test("not-found and uncertain eligibility are different outcomes", async ({ page }) => {
  await page.goto("/players/%23LQQV");
  await expect(page.getByRole("region", { name: "Player lookup" })).toContainText(
    "Player not found",
    { timeout: 30_000 },
  );
  // Checking the same tag again cannot help; the box holds it to fix a typo.
  await expect(page.getByRole("link", { name: "Try again", exact: true })).toHaveCount(0);
  const again = page.getByRole("searchbox", { name: "Search for the right tag" });
  await expect(again).toHaveValue("#LQQV");
  await again.fill("#LQQG");
  await again.press("Enter");
  await expect(page).toHaveURL(/\/players\/%23LQQG$/);
  await expect(page.getByRole("region", { name: "Player lookup" })).toContainText(
    "could not confirm",
    { timeout: 30_000 },
  );
  await expect(page.getByText("Current trophies", { exact: true })).toHaveCount(0);
});

test("first lookup works without JavaScript and exposes a temporary failure with retry", async ({
  browser,
}) => {
  // A lookup failing only with server errors runs three more times, five
  // seconds apart, before it fails; each run waits on the fixture's slow 503s.
  test.setTimeout(120_000);
  const context = await browser.newContext({ javaScriptEnabled: false });
  try {
    const page = await context.newPage();
    await page.goto("/?q=%23LQQJ");
    await expect(page.getByRole("region", { name: "Player lookup" })).toContainText(
      "Checking this tag",
    );
    await expect(async () => {
      await page.reload();
      await expect(page.getByRole("region", { name: "Player lookup" })).toContainText(
        "could not finish checking",
      );
    }).toPass({ timeout: 100_000, intervals: [1000] });
    await expect(
      page.getByRole("link", { name: "Try again", exact: true }),
    ).toBeVisible();
  } finally {
    await context.close();
  }
});

test("a Legend I player without a Season is explained, not prepared forever", async ({
  page,
}) => {
  // From its own address, since other tests spend the usual one's six lookups a minute.
  await page.setExtraHTTPHeaders({ "CF-Connecting-IP": "203.0.113.203" });
  test.setTimeout(150_000);
  const lookup = page.getByRole("region", { name: "Player lookup" });
  const headline =
    "Lookup Season 0 Clasher is in Legend League but hasn't played a Legend League battle this Season.";
  await expect(async () => {
    await page.goto("/players/%23LQQC");
    await expect(lookup).not.toContainText("Waiting to check");
  }).toPass({ timeout: 70_000, intervals: [5_000] });
  await expect(lookup).toContainText(headline, { timeout: 30_000 });

  // A later visit shows it at once, never reads saved data every second or
  // calls the check slow, but rereads it about once a minute.
  const reloads: Request[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/players/%23LQQC.data")) reloads.push(request);
  });
  // Hold the load event, as a slow image on a phone does, until the page has started.
  await page.route("**/held.png", (route) => void setTimeout(() => route.abort(), 2_000));
  await page.addInitScript(() => void (new Image().src = "/held.png"));
  await page.clock.install();
  await page.goto("/players/%23LQQC");
  await expect(lookup).toContainText(headline);
  // Finish loading and each reread before advancing time: while a response is
  // in flight, the page correctly skips the next minute's check.
  await page.waitForLoadState("networkidle");
  await page.clock.runFor(10_000);
  expect(reloads).toEqual([]);
  await page.clock.runFor(51_000);
  await expect.poll(() => reloads.length).toBe(1);
  await expect.poll(() => reloads.at(-1)!.timing().responseEnd).toBeGreaterThanOrEqual(0);
  await expect(lookup).toContainText(headline);
  await page.clock.runFor(61_000);
  await expect.poll(() => reloads.length).toBe(2);
  await expect.poll(() => reloads.at(-1)!.timing().responseEnd).toBeGreaterThanOrEqual(0);
  await expect(lookup).not.toContainText("taking longer");

  // A hidden tab pauses the rereads.
  await page.evaluate(() =>
    Object.defineProperty(document, "hidden", { configurable: true, value: true }),
  );
  await page.clock.runFor(125_000);
  expect(reloads).toHaveLength(2);
  await page.evaluate(() =>
    Object.defineProperty(document, "hidden", { configurable: true, value: false }),
  );
  await page.clock.runFor(61_000);
  await expect.poll(() => reloads.length).toBe(3);
  await expect.poll(() => reloads.at(-1)!.timing().responseEnd).toBeGreaterThanOrEqual(0);
  await expect(
    page.getByRole("heading", { name: "Lookup Season 0 Clasher" }),
  ).toBeVisible();
  await expect(page.locator(".player-identity")).toHaveText("#LQQCClanSynthetic Clan");
  await expect(page.locator(".player-trophy-count")).toHaveText("5,123");
  await expect(page.getByText("Current trophies", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Daily Legend log" })).toHaveCount(0);

  // Its unconfirmed trophies stay out of name search.
  await page.goto("/?q=Lookup%20Season%200%20Clasher");
  await expect(page.locator(".search-results")).not.toContainText("#LQQC");
});

const TIMED_OUT =
  "Couldn't refresh within one minute, so the page stopped checking. Showing saved results.";
const NOT_REFRESHED = "Couldn't refresh right now. Showing saved results.";
const UNAVAILABLE = "Saved data is still available, but the live service is unavailable.";

function refreshWork() {
  return {
    kind: "refresh-work",
    workId: randomUUID(),
    tag: "#2PP",
    state: "queued",
    progressPercent: 0,
    message: "Queued.",
    publishedAt: null,
  };
}

// Serves the saved page with a chosen check age; only an old one refreshes itself.
async function serveWithAge(page: Page, request: APIRequestContext, ageSeconds: number) {
  const html = await (await request.get("/players/%232PP")).text();
  await page.route("**/players/%232PP", async (route) =>
    route.fulfill({
      contentType: "text/html",
      body: await withServerAge(html, ageSeconds),
    }),
  );
}

for (const trigger of ["automatic", "manual"] as const) {
  test(`a ${trigger} Refresh whose submission hangs stops at the one-minute deadline`, async ({
    page,
    request,
  }) => {
    await serveWithAge(page, request, trigger === "automatic" ? 120 : 0);
    // Submissions never answer, so none spends the shared allowance.
    await page.addInitScript(() => {
      const realFetch = window.fetch;
      const submissions: AbortSignal[] = [];
      Object.assign(window, { submissions });
      window.fetch = (input, init) => {
        // React Router 8.5 sends a fetcher's submission as one Request.
        const request = input instanceof Request ? input : new Request(input, init);
        if (request.method !== "POST" || !request.url.includes("/refresh")) {
          return realFetch(input, init);
        }
        const signal = init?.signal ?? request.signal;
        submissions.push(signal);
        return new Promise((_, reject) =>
          signal.addEventListener("abort", () => reject(signal.reason)),
        );
      };
    });
    const submissions = () =>
      page.evaluate(() =>
        (window as unknown as { submissions: AbortSignal[] }).submissions.map(
          (signal) => signal.aborted,
        ),
      );
    const button = page.locator(".player-refresh-form button");
    const stopped = page.getByRole("alert").filter({ hasText: TIMED_OUT });

    await page.clock.install();
    await page.goto("/players/%232PP");
    if (trigger === "manual") {
      await page.waitForLoadState("networkidle");
      await button.click();
    }
    await expect.poll(submissions).toEqual([false]);
    await expect(button).toBeDisabled();
    await page.clock.runFor(59_000);
    await expect(stopped).toHaveCount(0);
    await page.clock.runFor(2_000);
    await expect(stopped).toBeVisible();
    await expect(button).toHaveText("Refresh");
    await expect(button).toBeEnabled();
    expect(await submissions()).toEqual([true]);
  });
}

for (const [stall, read] of [
  ["headers", "never sends headers"],
  ["body", "never finishes its body"],
  ["late", "answers after the deadline but before its timer runs"],
] as const) {
  test(`a Refresh status read that ${read} stops at the one-minute deadline`, async ({
    page,
    request,
  }) => {
    await serveWithAge(page, request, 0);
    const work = refreshWork();
    // The Refresh itself is faked, so it spends none of the shared allowance.
    await page.route("**/resources/players/*/refresh*", (route) =>
      route.fulfill({
        status: 202,
        contentType: "text/x-script",
        headers: { "X-Remix-Response": "yes" },
        body: encodePageData({ data: work }),
      }),
    );
    // Status reads never send headers, never finish their body, or answer a
    // completed Refresh only after the deadline.
    await page.addInitScript(
      ({ stall, complete }) => {
        const realFetch = window.fetch;
        const reads: AbortSignal[] = [];
        Object.assign(window, { statusReads: reads });
        window.fetch = (input, init) => {
          if (!String(input).includes("/refresh?workId=")) return realFetch(input, init);
          const signal = init!.signal!;
          reads.push(signal);
          const stop = (fail: (reason: unknown) => void) =>
            signal.addEventListener("abort", () => fail(signal.reason));
          if (stall === "headers") return new Promise((_, reject) => stop(reject));
          if (stall === "body") {
            const body = new ReadableStream({
              start: (stream) => stop((r) => stream.error(r)),
            });
            return Promise.resolve(new Response(body));
          }
          return new Promise((resolve) =>
            Object.assign(window, {
              answerLate: () => {
                const response = new Response(JSON.stringify(complete));
                const json = response.json.bind(response);
                response.json = () =>
                  json().finally(() => Object.assign(window, { answered: true }));
                resolve(response);
              },
            }),
          );
        };
      },
      {
        stall,
        complete: {
          ...work,
          kind: "refresh-status",
          state: "complete",
          progressPercent: 100,
          message: "Complete.",
          player: null,
        },
      },
    );
    const reads = () =>
      page.evaluate(() =>
        (window as unknown as { statusReads: AbortSignal[] }).statusReads.map(
          (signal) => signal.aborted,
        ),
      );
    const stopped = page.getByRole("alert").filter({ hasText: TIMED_OUT });
    const refresh = page.getByRole("region", { name: "Player refresh" });

    await page.clock.install();
    await page.goto("/players/%232PP");
    await page.waitForLoadState("networkidle");
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect.poll(reads).toEqual([false]);
    if (stall === "late") {
      await page.clock.runFor(5_000);
      const now = await page.evaluate(() => Date.now());
      await page.clock.setSystemTime(now + 56_000);
      await page.evaluate(() =>
        (window as unknown as { answerLate(): void }).answerLate(),
      );
      await expect.poll(() => page.evaluate(() => "answered" in window)).toBe(true);
      await expect(refresh).toContainText("Refreshing…");
      await expect(refresh).not.toContainText("Updated.");
      await page.clock.runFor(56_000);
    } else {
      await page.clock.runFor(59_000);
      await expect(stopped).toHaveCount(0);
      await page.clock.runFor(2_000);
    }
    await expect(stopped).toBeVisible();
    await expect(refresh).toContainText(NOT_REFRESHED);
    await expect(refresh.getByRole("progressbar")).toHaveCount(0);

    const readsAtDeadline = await reads();
    await page.clock.runFor(240_000);
    await expect(stopped).toBeVisible();
    await expect(refresh).not.toContainText("Updated.");
    const readsAfter = await reads();
    expect(readsAfter).toEqual(readsAtDeadline);
    if (stall === "late") {
      expect(readsAfter).toEqual([false]);
    } else {
      expect(readsAfter.length).toBeGreaterThanOrEqual(1);
      expect(readsAfter.every(Boolean)).toBe(true);
    }
  });
}

test("a failed Refresh status read replaces Refreshing… with saved results", async ({
  page,
  request,
}) => {
  await serveWithAge(page, request, 0);
  // The Refresh itself is faked, so it spends none of the shared allowance.
  await page.route("**/resources/players/*/refresh*", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({
          status: 202,
          contentType: "text/x-script",
          headers: { "X-Remix-Response": "yes" },
          body: encodePageData({ data: refreshWork() }),
        })
      : route.fulfill({
          status: 503,
          json: { error: { code: "unavailable", message: UNAVAILABLE } },
        }),
  );
  const refresh = page.getByRole("region", { name: "Player refresh" });

  await page.goto("/players/%232PP");
  await page.waitForLoadState("networkidle");
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: UNAVAILABLE })).toBeVisible();
  await expect(refresh).toContainText(NOT_REFRESHED);
  await expect(refresh).not.toContainText("Refreshing…");
  await expect(refresh.getByRole("progressbar")).toHaveCount(0);
});

test("a Refresh that fails after an earlier one completed does not say Updated.", async ({
  page,
  request,
}) => {
  await serveWithAge(page, request, 0);
  const work = refreshWork();
  let submissions = 0;
  // Both Refreshes are faked, so they spend none of the shared allowance.
  await page.route("**/resources/players/*/refresh*", (route) => {
    if (route.request().method() !== "POST") {
      return route.fulfill({
        json: {
          ...work,
          kind: "refresh-status",
          state: "complete",
          progressPercent: 100,
          message: "Complete.",
          player: null,
        },
      });
    }
    submissions++;
    return route.fulfill({
      status: submissions === 1 ? 202 : 503,
      contentType: "text/x-script",
      headers: { "X-Remix-Response": "yes" },
      body: encodePageData({
        data:
          submissions === 1
            ? work
            : { error: { code: "unavailable", message: UNAVAILABLE } },
      }),
    });
  });
  const refresh = page.getByRole("region", { name: "Player refresh" });
  const button = page.getByRole("button", { name: "Refresh", exact: true });

  await page.goto("/players/%232PP");
  await page.waitForLoadState("networkidle");
  await button.click();
  await expect(refresh).toContainText("Updated.");
  await button.click();
  await expect(page.getByRole("alert").filter({ hasText: UNAVAILABLE })).toBeVisible();
  await expect(refresh).toHaveCount(0);
  expect(submissions).toBe(2);
});

test("an accepted automatic Refresh does not read the page again before it ends", async ({
  page,
  request,
}) => {
  await serveWithAge(page, request, 120);
  const work = refreshWork();
  const keys: (string | null)[] = [];
  await page.route("**/resources/players/*/refresh*", (route) => {
    if (route.request().method() !== "POST")
      return route.fulfill({
        json: { ...work, kind: "refresh-status", state: "failed", player: null },
      });
    keys.push(new URLSearchParams(route.request().postData()!).get("idempotencyKey"));
    return route.fulfill({
      status: 202,
      contentType: "text/x-script",
      headers: { "X-Remix-Response": "yes" },
      body: encodePageData({ data: work }),
    });
  });
  const pageReads: string[] = [];
  page.on("request", (sent) => {
    if (sent.url().includes("/players/%232PP.data")) pageReads.push(sent.url());
  });

  await page.goto("/players/%232PP");
  await expect(page.getByRole("region", { name: "Player refresh" })).toContainText(
    NOT_REFRESHED,
  );
  await page.waitForLoadState("networkidle");
  expect(pageReads).toEqual([]);

  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect.poll(() => keys.length).toBe(2);
  expect(keys[1]).not.toBe(keys[0]);
});
