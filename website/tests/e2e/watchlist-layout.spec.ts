import { expect, test, type Page } from "@playwright/test";

import type { GroupsLoaderData } from "../../app/routes/account.groups";
import type { GroupCompareLoaderData } from "../../app/routes/account.groups.$groupId";
import { blogFixtureOrigin } from "../fixtures/test-values";
import { worstComparison } from "../fixtures/worst-case-accounts";
import { worstCasePlayers } from "../fixtures/worst-case-players";
import { encodePageData } from "./helpers/player-page";

test.use({ baseURL: blogFixtureOrigin });

const comparison = worstComparison(14);

const root = {
  loggedIn: false,
  accountLabel: null,
  accountUsername: null,
  logoutIdempotencyKey: null,
  updateStatus: null,
};

async function open(page: Page, path: string, route: string, data: unknown) {
  await page.route(`**${path.split("?")[0]}.data*`, (request) =>
    request.fulfill({
      contentType: "text/x-script",
      body: encodePageData({ root: { data: root }, [route]: { data } }),
    }),
  );
  await page.goto("/blog", { waitUntil: "networkidle" });
  await page.clock.install({ time: new Date(comparison.generatedAt) });
  await page.evaluate((path) => {
    history.pushState(null, "", path);
    dispatchEvent(new PopStateEvent("popstate"));
  }, path);
}

async function openCompare(page: Page) {
  const data: GroupCompareLoaderData = {
    comparison,
    days: 14,
    sort: "net",
    notFound: false,
    tooLarge: null,
    error: null,
  };
  await open(
    page,
    `/account/watchlists/${comparison.groupId}`,
    "routes/account.groups.$groupId",
    data,
  );
  await expect(page.locator(".compare-row")).toHaveCount(20);
}

async function edges(page: Page, selector: string) {
  const box = (await page.locator(selector).first().boundingBox())!;
  return {
    left: Math.round(box.x),
    right: Math.round(box.x + box.width),
    top: Math.round(box.y),
    bottom: Math.round(box.y + box.height),
  };
}

test("Compare fits its page from a tablet to a desktop", async ({ page }) => {
  await openCompare(page);
  for (const width of [768, 834, 1008, 1009, 1024, 1152, 1153, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    const over = await page
      .locator("html, .compare-board")
      .evaluateAll((boxes) => boxes.map((box) => box.scrollWidth - box.clientWidth));
    expect(over, `at ${width}px`).toEqual([0, 0]);
  }
  for (const width of [834, 1008]) {
    await page.setViewportSize({ width, height: 900 });
    for (const figure of ["sub-count", "rate-average", "stale"])
      await expect(
        page.locator(`.compare-row td .compare-${figure}`).first(),
        `at ${width}px`,
      ).toBeVisible();
  }
});

async function openWatchlists(page: Page) {
  const key = "3be934b5-68fa-4741-8c7b-e03592e4ad70";
  const id = comparison.groupId;
  const data: GroupsLoaderData = {
    limits: comparison.limits,
    season: comparison.season,
    seasonEnd: comparison.calendar.season_end,
    groups: [
      {
        groupId: id,
        name: comparison.name,
        tags: comparison.players.map(({ tag }) => tag),
        players: comparison.players.map((player) => ({ ...player, state: "tracking" })),
      },
    ],
    previews: {
      [id]: comparison.players.map((player) => ({
        ...player,
        state: "tracking",
        today: player.today?.net ?? null,
        days: player.days.slice(-7).map(({ net }) => net),
      })),
    },
    previewDays: "30 Jul–5 Aug",
    createIdempotencyKey: key,
    updateIdempotencyKeys: { [id]: key },
    deleteIdempotencyKeys: { [id]: key },
    addIdempotencyKeys: { [id]: key },
    removeIdempotencyKeys: {
      [id]: Object.fromEntries(comparison.players.map(({ tag }) => [tag, key])),
    },
    error: null,
  };
  await open(page, "/account/watchlists", "routes/account.groups", data);
}

test("the Last 7 days note opens inside the screen", async ({ page }) => {
  await openWatchlists(page);
  await page.locator(".last-days-info > summary").click();
  for (const width of [320, 390, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const note = await edges(page, ".last-days-body");
    expect(note.left, `at ${width}px`).toBeGreaterThanOrEqual(0);
    expect(note.right, `at ${width}px`).toBeLessThanOrEqual(width);
  }
});

test("Edit builds its forms when first opened and keeps a draft after closing", async ({
  page,
}) => {
  await openWatchlists(page);
  const card = page.locator(".group-card");
  const edit = card.locator(".group-edit");
  const toggle = card.getByRole("link", { name: "Edit", exact: true });
  await expect(card.locator(".group-member-list > li")).toHaveCount(20);
  await expect(edit).toHaveCount(0);

  const press = async () => {
    await card.locator(".group-more > summary").press("Enter");
    await toggle.press("Enter");
  };
  await press();
  const name = edit.getByRole("textbox", { name: "Watchlist name" });
  await expect(name).toHaveValue(comparison.name);
  await expect(edit.getByRole("button", { name: /^Remove / })).toHaveCount(20);
  await name.fill("Half a new name");
  const form = await edit.elementHandle();

  await press();
  await expect(name).toBeHidden();
  await press();
  await expect(name).toHaveValue("Half a new name");
  expect(await edit.evaluate((now, before) => now === before, form)).toBe(true);
});

test.describe("on a touch phone", () => {
  test.use({ hasTouch: true, isMobile: true });

  test("Compare's Earlier and Later sit clear of the bars", async ({ page }) => {
    await openCompare(page);
    for (const width of [320, 390, 430]) {
      await page.setViewportSize({ width, height: 844 });
      const gaps = await page.locator(".compare-row").evaluateAll((rows) =>
        rows.map((row) => {
          const bars = row.querySelector(".trend")!.getBoundingClientRect();
          const steps = row.querySelector(".graph-steps")!.getBoundingClientRect();
          return steps.height ? steps.top - bars.bottom : null;
        }),
      );
      expect(gaps, `at ${width}px`).toHaveLength(20);
      for (const gap of gaps) expect(gap, `at ${width}px`).toBeGreaterThanOrEqual(0);
    }
  });

  test("Rankings keeps the Season menu right of the search, and matches a whole row under both and You", async ({
    page,
  }) => {
    const data = {
      leaderboard: null,
      error: null,
      pageUnavailableUrl: null,
      latestDailyUrl: null,
      seasons: [
        {
          seasonId: "1759726800",
          seasonStart: "2025-10-06T05:00:00Z",
          seasonEnd: "2025-11-03T05:00:00Z",
          published: true,
        },
        {
          seasonId: "1762146000",
          seasonStart: "2025-11-03T05:00:00Z",
          seasonEnd: "2025-12-01T05:00:00Z",
          published: false,
        },
      ],
      view: "live",
      query: "clasher",
      search: {
        exactTag: null,
        hasMore: false,
        results: worstCasePlayers,
      },
      focusTag: null,
      focusRank: null,
      me: { tag: "#Q0002", rank: 2_967 },
    };
    await open(
      page,
      "/leaderboards/tracked?view=live&page=1&q=clasher",
      "routes/tracked-leaderboard",
      data,
    );
    for (const width of [320, 390, 430]) {
      await page.setViewportSize({ width, height: 844 });
      const row = await edges(page, ".rankings-controls");
      const matches = await edges(page, ".rank-search-results");
      expect([matches.left, matches.right], `at ${width}px`).toEqual([
        row.left,
        row.right,
      ]);
      const search = await edges(page, ".rank-search-controls");
      const menu = await edges(page, ".season-menu select");
      expect(menu.left, `at ${width}px`).toBeGreaterThanOrEqual(search.right);
      expect(menu.right, `at ${width}px`).toBeLessThanOrEqual(row.right);
      expect(menu.top, `at ${width}px`).toBeLessThan(search.bottom);
      expect(menu.bottom - menu.top, `at ${width}px`).toBeGreaterThanOrEqual(44);
      for (const control of [".rank-search-controls", ".season-menu", ".jump-to-me"]) {
        const { bottom } = await edges(page, control);
        expect(matches.top, `${control} at ${width}px`).toBeGreaterThanOrEqual(bottom);
      }
    }
    await page.setViewportSize({ width: 641, height: 844 });
    const field = await edges(page, "#rank-query");
    expect(field.right - field.left, "room to type at 641px").toBeGreaterThanOrEqual(64);
    const row = await edges(page, ".rankings-controls");
    expect((await edges(page, ".season-menu select")).right).toBeLessThanOrEqual(
      row.right,
    );
  });
});
