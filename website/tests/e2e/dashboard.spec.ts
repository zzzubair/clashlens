import { expect, test, type Page, type Route } from "@playwright/test";

import {
  ensureAccount,
  expectNoPageErrors,
  linkPlayer,
  expectNoSeriousAccessibilityViolations,
  signIn,
  trackPageErrors,
} from "./helpers/account";

// A fake Clash API player in Legend League that no other browser test links.
const TAG = "#Q00VJ";

// These Clashers browse from their own address, so their links do not share the
// website's six a minute per address with other browser tests.
test.use({ extraHTTPHeaders: { "CF-Connecting-IP": "203.0.113.201" } });

// Card IDs, in the order the editor's Add list shows hidden cards.
const ALL_CARDS = [
  "legend-day",
  "legend-clock",
  "bases",
  "goal",
  "armies-defense",
  "rivals-watch",
  "heat-map",
  "cutoffs",
  "season-graph",
  "recent-form",
  "offense-consistency",
  "group-watch",
  "armies-offense",
];
const TITLES: Record<string, string> = {
  "legend-day": "Legend day",
  "legend-clock": "Legend clock",
  bases: "Bases you attacked",
  goal: "Goal",
  "armies-defense": "Armies on defense",
  "rivals-watch": "Rivals watch",
  "heat-map": "Season heat map",
  cutoffs: "Cutoffs",
  "season-graph": "Season graph",
  "recent-form": "Recent form",
  "offense-consistency": "Offense consistency",
  "group-watch": "Watchlist",
  "armies-offense": "Armies on offense",
};
const DEFAULT_CARDS = [
  "legend-day",
  "legend-clock",
  "bases",
  "rivals-watch",
  "heat-map",
  "goal",
  "armies-defense",
];

// The default layout as the editor lists it; on the page Rivals watch sits
// right after the Legend clock, beside its countdown.
const DEFAULT_SHOWN = [
  "legend-day",
  "legend-clock",
  "rivals-watch",
  "bases",
  "heat-map",
  "goal",
  "armies-defense",
];

/** The card IDs on the page, in order. */
const cardOrder = (page: Page) =>
  page
    .locator(".db-grid > [data-card]")
    .evaluateAll((cards) => cards.map((card) => card.getAttribute("data-card")));
const card = (page: Page, id: string) => page.locator(`.db-grid > [data-card="${id}"]`);
const editor = (page: Page) => page.getByRole("dialog", { name: "This page shows" });
const openEditor = async (page: Page) => {
  await page.getByRole("button", { name: "Choose what this page shows" }).click();
  await expect(editor(page)).toBeVisible();
  return editor(page);
};

/**
 * The dashboard once its player is tracked. The default cards show straight
 * away: the old first-use layout prompt is gone.
 */
async function waitForCards(page: Page, path = "/") {
  await expect(async () => {
    await page.goto(path);
    await expect(card(page, "legend-day")).toBeVisible({ timeout: 3_000 });
  }).toPass({ intervals: [2_000], timeout: 60_000 });
}

test("a Clasher builds a dashboard, keeps it after a reload, and reads it on a phone", async ({
  page,
}) => {
  test.setTimeout(150_000);
  const errors = trackPageErrors(page);
  await page.route("**/authorize?*", async (route) => {
    const url = new URL(route.request().url());
    url.searchParams.set("login_hint", "fixture-google-subject-3201");
    await route.continue({ url: url.href });
  });
  await signIn(page);
  await ensureAccount(page, "lensboard", "Lens Board");

  await page.goto("/account/verify-player");
  await linkPlayer(page, TAG);

  await waitForCards(page);
  await expect.poll(() => cardOrder(page)).toEqual(DEFAULT_SHOWN);

  // The editor moves, hides and adds cards; Save keeps it as the user's own layout.
  let sheet = await openEditor(page);
  await expect(sheet.locator(".db-order > li")).toHaveText(
    DEFAULT_CARDS.map((id) => TITLES[id]!),
  );
  await sheet.getByRole("button", { name: "Move Goal up" }).click();
  await sheet.getByRole("button", { name: "Hide Season heat map" }).click();
  for (const id of [...ALL_CARDS.slice(7), "heat-map"]) {
    const add = sheet.locator(".db-hidden").getByRole("button", {
      name: TITLES[id],
      exact: true,
    });
    await add.click();
    await expect(add).toHaveCount(0);
  }
  await expect(sheet.locator(".db-hidden")).toHaveCount(0);
  await sheet.getByRole("button", { name: "Save", exact: true }).click();
  await expect(sheet).toBeHidden();
  const own = [
    "legend-day",
    "legend-clock",
    "bases",
    "rivals-watch",
    "goal",
    "armies-defense",
    ...ALL_CARDS.slice(7),
    "heat-map",
  ];
  await expect.poll(() => cardOrder(page)).toEqual(own);
  await page.reload();
  await expect.poll(() => cardOrder(page)).toEqual(own);
  // Every card reads from the real stack without failing.
  for (const id of ALL_CARDS) {
    await expect(card(page, id)).toBeVisible();
    await expect(card(page, id)).not.toContainText(/Could not load|Not loaded\./);
  }

  // An army card's day switch reads the chosen days without leaving the page,
  // keeping the numbers already shown until they arrive.
  const armies = card(page, "armies-defense");
  const shown = await armies.evaluateHandle((card) => {
    const texts: string[] = [];
    new MutationObserver(() => texts.push(card.textContent ?? "")).observe(card, {
      childList: true,
      characterData: true,
      subtree: true,
    });
    return texts;
  });
  const days = armies.getByRole("group", { name: "Days" });
  await days.getByRole("button", { name: "3 days" }).click();
  await expect(days.getByRole("button", { name: "3 days" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(armies).not.toContainText("Loading…");
  await expect(armies).not.toContainText(/aren.t available/);
  expect(
    (await shown.jsonValue()).filter((text) => /aren.t available/.test(text)),
  ).toEqual([]);

  // The two offense cards also show the whole Season so far.
  for (const id of ["armies-offense", "offense-consistency"]) {
    const region = card(page, id);
    const season = region.getByRole("button", { name: "Season" });
    await season.click();
    await expect(season).toHaveAttribute("aria-pressed", "true");
    await expect(region).not.toContainText("Loading…");
    await expect(region).not.toContainText(/aren.t available|Could not load/);
  }
  // Recent form switches between 3 and 7 days, and the heat map between
  // net, offense and defense, in place.
  for (const [id, choices] of [
    ["recent-form", ["3 days", "7 days"]],
    ["heat-map", ["Offense", "Defense", "Net"]],
  ] as const) {
    for (const choice of choices) {
      const button = card(page, id).getByRole("button", { name: choice, exact: true });
      if (!(await button.count())) continue; // the card is still waiting for a finished day
      await button.click();
      await expect(button).toHaveAttribute("aria-pressed", "true");
    }
  }

  // A day switch whose read fails on the way, a dropped connection or a 502
  // from the server in front of the website, says so in that card alone.
  const armiesRead = /\/resources\/players\/[^/]+\/armies\?/;
  const logged = errors.length;
  for (const fail of [
    (route: Route) => route.abort(),
    (route: Route) => route.fulfill({ status: 502, body: "Bad Gateway" }),
  ]) {
    await page.route(armiesRead, fail);
    await days.getByRole("button", { name: "Custom" }).click();
    // The range starts at the days shown (3); two steps right make 5.
    const range = armies.getByRole("slider", { name: "Number of days" });
    await range.focus();
    await range.press("ArrowRight");
    await range.press("ArrowRight");
    await expect(armies).toContainText("Last 5 days");
    await armies.getByRole("button", { name: "Show", exact: true }).click();
    await expect(armies).toContainText("Army numbers aren’t available right now.");
    await expect.poll(() => cardOrder(page)).toEqual(own);
    await page.unroute(armiesRead);
    await days.getByRole("button", { name: "3 days" }).click();
    await expect(armies).not.toContainText("Loading…");
    await expect(armies).not.toContainText(/aren.t available/);
  }
  // The browser logs the two failed reads; nothing else went wrong.
  await expect
    .poll(() => errors.slice(logged))
    .toEqual([
      expect.stringContaining("net::ERR_FAILED"),
      expect.stringContaining("502"),
    ]);
  errors.splice(logged);

  // Bases you attacked's day buttons read an earlier day and come back to
  // today, without leaving the page. On Day 1 there is no earlier day. Quick
  // clicks read only the day the clicking stops on.
  const bases = card(page, "bases");
  const earlier = bases.getByRole("button", { name: "Earlier Legend day" });
  const later = bases.getByRole("button", { name: "Later Legend day" });
  await expect(bases).toContainText("· today");
  if (await earlier.isEnabled()) {
    const asked: string[] = [];
    page.on("request", (request) => {
      const day = /\/bases\?day=(\d+)/.exec(request.url())?.[1];
      if (day) asked.push(day);
    });
    // Browser time stands still for both clicks, however slow the runner,
    // then moves past the pause before a read.
    await page.clock.install();
    await page.clock.pauseAt(Date.now() + 5_000);
    await earlier.click();
    const twice = await earlier.isEnabled();
    if (twice) await earlier.click();
    await page.clock.runFor(1_000);
    await page.clock.resume();
    await expect(bases).not.toContainText("· today");
    await expect(bases).not.toContainText("Loading Day");
    await expect(bases).not.toContainText("couldn’t be read");
    expect(asked).toHaveLength(1);
    await later.click();
    if (twice) await later.click();
    await expect(bases).toContainText("· today");
  }

  // The Goal takes a rank from 1 to 10,000; a saved Goal names its card.
  sheet = await openEditor(page);
  const goal = sheet.getByLabel("Goal: finish in the top");
  const save = sheet.getByRole("button", { name: "Save", exact: true });
  await goal.fill("10001");
  await expect(sheet).toContainText("A whole number from 1 to 10,000.");
  await expect(save).toBeDisabled();
  await goal.fill("10000");
  await expect(sheet).not.toContainText("A whole number");
  await expect(save).toBeEnabled();
  await goal.fill("50");
  await save.click();
  await expect(sheet).toBeHidden();
  await expect(card(page, "goal").getByRole("heading")).toHaveText("Goal: top 50");

  // Use the default puts the default layout back, and it stays after a reload.
  sheet = await openEditor(page);
  await sheet.getByRole("button", { name: "Use the default" }).click();
  await expect(sheet.locator(".db-order > li")).toHaveText(
    DEFAULT_CARDS.map((id) => TITLES[id]!),
  );
  // The sheet closes at once; reload only after the save has landed.
  const saved = page.waitForResponse(
    (response) => response.request().method() === "POST" && response.ok(),
  );
  await sheet.getByRole("button", { name: "Save", exact: true }).click();
  await expect(sheet).toBeHidden();
  await saved;
  await page.reload();
  await expect.poll(() => cardOrder(page)).toEqual(DEFAULT_SHOWN);
  await expect(card(page, "goal").getByRole("heading")).toHaveText("Goal: top 50");
  await expectNoSeriousAccessibilityViolations(page);

  // On a phone the cards stack full width, with nothing wider than the screen.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect.poll(() => cardOrder(page)).toEqual(DEFAULT_SHOWN);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  const boxes = (
    await page
      .locator(".db-grid > [data-card]")
      .evaluateAll((cards) => cards.map((card) => card.getBoundingClientRect().toJSON()))
  ).sort((a, b) => a.top - b.top);
  expect(boxes.length).toBeGreaterThan(0);
  for (const [index, box] of boxes.entries()) {
    expect(box.width).toBe(boxes[0]!.width);
    if (index > 0) expect(box.top).toBeGreaterThanOrEqual(boxes[index - 1]!.bottom);
  }
  // The compact/full clock toggle is gone; the one clock fits the phone.
  const clock = card(page, "legend-clock");
  expect(await clock.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
  // On a touch phone the day buttons are a thumb's size: 44 px wide, and a
  // tap up to 7 px above or below one still lands on it.
  const phone = await page
    .context()
    .browser()!
    .newContext({
      baseURL: new URL(page.url()).origin,
      storageState: await page.context().storageState(),
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    });
  const phonePage = await phone.newPage();
  await phonePage.goto("/");
  for (const name of ["Earlier Legend day", "Later Legend day"]) {
    const button = card(phonePage, "bases").getByRole("button", { name });
    await button.scrollIntoViewIfNeeded();
    const box = (await button.boundingBox())!;
    expect(box.width).toBeGreaterThanOrEqual(44);
    const reached = await button.evaluate((node, box) => {
      const x = box.x + box.width / 2;
      return [box.y - 7, box.y + box.height + 7].map((y) =>
        node.contains(document.elementFromPoint(x, y)),
      );
    }, box);
    expect(reached).toEqual([true, true]);
  }
  await phone.close();

  // A phone opens the editor from the same button, on screen.
  sheet = await openEditor(page);
  await expect(sheet).toBeInViewport();
  await sheet.getByRole("button", { name: "Close" }).click();
  await expect(sheet).toBeHidden();

  expectNoPageErrors(errors);
});

/** Sign in as the fixture's Google user `subject`, with an account and these players linked. */
async function signInWithPlayers(
  page: Page,
  subject: string,
  username: string,
  tags: string[],
) {
  await page.route("**/authorize?*", async (route) => {
    const url = new URL(route.request().url());
    url.searchParams.set("login_hint", subject);
    await route.continue({ url: url.href });
  });
  await signIn(page);
  await ensureAccount(page, username, "Lens Switch");
  for (const tag of tags) {
    await page.goto("/account/verify-player");
    await linkPlayer(page, tag);
  }
}

test("a switch shows the chosen player at once, never the last one's numbers, and a save reads only what it changes", async ({
  page,
}) => {
  test.setTimeout(180_000);
  const errors = trackPageErrors(page);
  // Two fake Clash API players in Legend League that no other browser test links.
  const [first, second] = ["#Q00VC", "#Q00VU"] as const;
  await signInWithPlayers(page, "fixture-google-subject-3202", "lensswitch", [
    first,
    second,
  ]);
  await waitForCards(page, `/?player=${encodeURIComponent(first)}`);
  await expect.poll(() => cardOrder(page)).toEqual(DEFAULT_SHOWN);
  // On a 360px phone two players' tabs scroll in their row, not the page.
  await page.setViewportSize({ width: 360, height: 740 });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBe(360);
  await page.setViewportSize({ width: 1280, height: 720 });

  const accounts = page.getByRole("navigation", { name: "Your Clash players" });
  const tab = (tag: string) =>
    accounts.locator(`a[href$="player=${encodeURIComponent(tag)}"]`);
  const name = async (tag: string) => (await tab(tag).textContent())!.trim();
  const heroName = page.locator(".db-hero .db-name");
  const legendDay = card(page, "legend-day");
  await expect(heroName).toHaveText(await name(first));
  await expect(legendDay).not.toContainText("Not loaded.");
  const firstDay = await legendDay.textContent();
  // Every change on the page: the selected tab, the name above the cards and
  // the Legend day card.
  await page.evaluate(() => {
    const shown: [string | null, string | null, string][] = [];
    const record = () =>
      shown.push([
        document
          .querySelector('nav[aria-label="Your Clash players"] [aria-current="page"]')
          ?.textContent?.trim() ?? null,
        document.querySelector(".db-hero .db-name")?.textContent?.trim() ?? null,
        document.querySelector('[data-card="legend-day"]')?.textContent ?? "",
      ]);
    new MutationObserver(record).observe(document.querySelector("main")!, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
    });
    Object.assign(window, { shown });
  });
  const shownStates = () =>
    page.evaluate(
      () =>
        (window as unknown as { shown: [string | null, string | null, string][] }).shown,
    );

  // A slow answer: the new tab, its name and empty cards show before it arrives.
  const slow = /\/_\.data/;
  await page.route(slow, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1_500));
    await route.fallback();
  });
  await tab(second).click();
  await expect(tab(second)).toHaveAttribute("aria-current", "page", { timeout: 500 });
  await expect(heroName).toHaveText(await name(second), { timeout: 500 });
  await expect(legendDay).toContainText("Not loaded.", { timeout: 500 });
  await expect(legendDay).not.toContainText("Not loaded.");
  const secondDay = await legendDay.textContent();
  // Quick switches back and forth end on the last one picked.
  await tab(first).click();
  await tab(second).click();
  await tab(first).click();
  await expect(tab(first)).toHaveAttribute("aria-current", "page");
  await expect(heroName).toHaveText(await name(first));
  await expect(legendDay).not.toContainText("Not loaded.");
  await page.unroute(slow);
  // The name above the cards always followed the chosen tab, and under each
  // tab the Legend day card was empty or that player's own. (Fake players with
  // no battles yet can show the same day; then only the empty state is proven.)
  const states = await shownStates();
  expect(states.length).toBeGreaterThan(0);
  const own = new Map([
    [await name(first), firstDay],
    [await name(second), secondDay],
  ]);
  for (const [selected, hero, day] of states) {
    expect(hero).toBe(selected);
    if (!day.includes("Not loaded.")) expect(day).toBe(own.get(selected!));
  }

  // Saves answer with the settings as saved: no reload of the page's data.
  const reads: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname.endsWith(".data"))
      reads.push(`${request.method()} ${url.pathname}${url.search}`);
  });
  const gets = () => reads.filter((read) => read.startsWith("GET"));
  const kept = page.locator('[data-card="legend-clock"] > :last-child');
  await kept.evaluate((element) => element.setAttribute("data-kept", ""));

  // Moving a card (the old drag grip is gone; the editor's arrows move it) saves
  // the order without reading any card again.
  let sheet = await openEditor(page);
  for (let step = 0; step < 5; step++)
    await sheet.getByRole("button", { name: "Move Goal up" }).click();
  await sheet.getByRole("button", { name: "Save", exact: true }).click();
  await expect(sheet).toBeHidden();
  const moved = ["goal", ...DEFAULT_CARDS.filter((id) => id !== "goal")];
  await expect.poll(() => cardOrder(page)).toEqual(moved);
  await expect
    .poll(() => reads.filter((read) => read.startsWith("POST")))
    .toHaveLength(1);
  // Cards already shown stay as they were, without being read again.
  await expect(kept).toHaveAttribute("data-kept", "");
  expect(gets()).toEqual([]);

  // Rating bases another way changes the card in place.
  const ratings = card(page, "bases").getByRole("group", { name: "Rate bases by" });
  const heldBefore = await ratings
    .getByRole("button", { name: "Held %" })
    .getAttribute("aria-pressed");
  const other = heldBefore === "true" ? "Trophies" : "Held %";
  await ratings.getByRole("button", { name: other }).click();
  await expect(ratings.getByRole("button", { name: other })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect
    .poll(() => reads.filter((read) => read.startsWith("POST")))
    .toHaveLength(2);
  expect(gets()).toEqual([]);

  // A new Goal reads the Goal card alone.
  sheet = await openEditor(page);
  await sheet.getByLabel("Goal: finish in the top").fill("50");
  await sheet.getByRole("button", { name: "Save", exact: true }).click();
  await expect(sheet).toBeHidden();
  await expect(card(page, "goal").getByRole("heading")).toHaveText("Goal: top 50");
  await expect.poll(() => gets()).toHaveLength(1);
  expect(gets()[0]).toContain(`player=${encodeURIComponent(first)}`);
  expect(gets()[0]).toContain("cards=goal");
  await expect(kept).toHaveAttribute("data-kept", "");

  // A slow Goal read never holds up the next save: Bases changes at once.
  const slowGoal = async (route: Route) => {
    const request = route.request();
    if (request.method() === "GET" && new URL(request.url()).searchParams.get("cards"))
      await new Promise((resolve) => setTimeout(resolve, 4_000));
    await route.fallback();
  };
  await page.route(slow, slowGoal);
  sheet = await openEditor(page);
  await sheet.getByLabel("Goal: finish in the top").fill("40");
  await sheet.getByRole("button", { name: "Save", exact: true }).click();
  await expect(sheet).toBeHidden();
  await ratings
    .getByRole("button", { name: heldBefore === "true" ? "Held %" : "Trophies" })
    .click();
  await expect(
    ratings.getByRole("button", { name: heldBefore === "true" ? "Held %" : "Trophies" }),
  ).toHaveAttribute("aria-pressed", "true", { timeout: 1_500 });
  await expect(card(page, "goal").getByRole("heading")).toHaveText("Goal: top 40", {
    timeout: 10_000,
  });
  await expect(card(page, "goal")).not.toContainText("Not loaded.", { timeout: 10_000 });
  await page.unroute(slow, slowGoal);

  // A save that lands after a switch shows on the new player's dashboard.
  const slowSave = async (route: Route) => {
    if (route.request().method() === "POST")
      await new Promise((resolve) => setTimeout(resolve, 2_000));
    await route.fallback();
  };
  await page.route(slow, slowSave);
  sheet = await openEditor(page);
  await sheet.getByRole("button", { name: "Move Goal down" }).click();
  await sheet.getByRole("button", { name: "Save", exact: true }).click();
  await tab(second).click();
  await expect(tab(second)).toHaveAttribute("aria-current", "page");
  const later = ["legend-day", "goal", ...moved.slice(2)];
  await expect.poll(() => cardOrder(page)).toEqual(later);
  await expect(heroName).toHaveText(await name(second));
  await expect(legendDay).not.toContainText("Not loaded.");
  await page.unroute(slow, slowSave);

  // A card read again that comes back for another player is never shown.
  const goalBefore = await card(page, "goal")
    .locator(".db-goal, .db-pending")
    .textContent();
  let forged = 0;
  const otherPlayer = async (route: Route) => {
    const url = new URL(route.request().url());
    if (route.request().method() !== "GET" || !url.searchParams.get("cards"))
      return route.fallback();
    forged++;
    url.searchParams.set("player", first);
    await route.continue({ url: url.href });
  };
  await page.route(slow, otherPlayer);
  sheet = await openEditor(page);
  await sheet.getByLabel("Goal: finish in the top").fill("30");
  await sheet.getByRole("button", { name: "Save", exact: true }).click();
  await expect(sheet).toBeHidden();
  await expect.poll(() => forged).toBe(1);
  await page.waitForLoadState("networkidle");
  const goalAfter = card(page, "goal");
  await expect(async () => {
    const text = await goalAfter.textContent();
    expect(
      text?.includes("Could not load") || text?.includes(goalBefore ?? "\0"),
      `Goal card shows ${text}`,
    ).toBe(true);
  }).toPass({ timeout: 5_000 });
  await page.unroute(slow, otherPlayer);

  // Everything saved is still there after a reload.
  await page.reload();
  await expect.poll(() => cardOrder(page)).toEqual(later);
  await expect(card(page, "goal").getByRole("heading")).toHaveText("Goal: top 30");
  expectNoPageErrors(errors);
});
