import { playerPage } from "../fixtures/player-route-data";
import {
  logFacts,
  EMPTY_SUMMARY_FACTS,
  RAW_SUMMARY_FACTS,
  UNKNOWN_END,
  VERIFIED,
} from "../fixtures/player-route-data";
vi.mock("../../app/services/players.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/players.server")>();
  return {
    ...actual,
    getPlayer: async (...args: Parameters<typeof actual.getPlayer>) =>
      mocks.createPythonClient().getPlayer(...args),
    getPlayerSeasons: async (...args: Parameters<typeof actual.getPlayerSeasons>) =>
      mocks.createPythonClient().getPlayerSeasons(...args),
    getPlayerSeason: async (...args: Parameters<typeof actual.getPlayerSeason>) =>
      mocks.createPythonClient().getPlayerSeason(...args),
    getPlayerDay: async (...args: Parameters<typeof actual.getPlayerDay>) =>
      mocks.createPythonClient().getPlayerDay(...args),
  };
});
import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  createPythonClient: vi.fn(),
  getPlayerLookup: vi.fn(),
}));

vi.mock("../../app/services/player-lookup.server", () => ({
  getPlayerLookup: mocks.getPlayerLookup,
  startPlayerLookup: vi.fn(),
}));

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return { ...actual, createPythonClient: mocks.createPythonClient };
});

import type {
  HistoricalSeasonDayEntry,
  HistoricalSeasonSummary,
  PlayerPage,
  RankedDaySummary,
  SavedDayBattles,
} from "../../app/lib/contracts";
import { selectPlayerHistory } from "../../app/lib/player-lookup-text";
import PlayerRoute, { loader as playerLoader } from "../../app/routes/player";
import { PythonApiError } from "../../app/services/python-response.server";

const TAG = "#2PP";
const SEASON = "1788757200";

const DAY: HistoricalSeasonDayEntry = {
  dayNumber: 24,
  start: "2026-09-30T05:00:00Z",
  end: "2026-10-01T05:00:00Z",
  seasonId: null,
  presentation: { ...VERIFIED, status: "calculated", battle_net: 10 },
  state: "Complete",
  coverage: "complete",
  startTrophies: 5500,
  endTrophies: 5470,
  eodState: null,
  eodChange: null,
  eodChangeState: null,
  attacks: 8,
  defenses: 8,
  attackGain: 30,
  defenseLoss: 20,
  netChange: -30,
  hasAdjustment: false,
  adjustmentTotal: null,
  flags: [],
};

// Five of 28 days; the -30 daily change includes a 40-trophy automatic loss.
const SUMMARY: HistoricalSeasonSummary = {
  kind: "player-season-summary",
  ...RAW_SUMMARY_FACTS,
  ...EMPTY_SUMMARY_FACTS,
  tag: TAG,
  seasonId: SEASON,
  summaryStatistics: {
    attack: { perDay: 320, perBattle: 40 },
    defense: { perDay: 260, perBattle: 32.5 },
  },
  seasonShape: {
    seasonStart: Date.parse("2026-09-07T05:00:00Z"),
    today: 29,
    kinds: Array(28).fill("legend"),
    runs: [{ first: 1, last: 28, signedUp: 1, promoted: false, dropped: false }],
    partial: false,
    outsideNow: false,
    legendDays: { expected: 28, saved: 5 },
    lastLegendDay: DAY,
  },
  seasonStart: "2026-09-07T05:00:00Z",
  seasonEnd: "2026-10-05T05:00:00Z",
  startTrophies: null,
  endTrophies: 5800,
  finalRank: 321,
  attackCount: 40,
  attackGain: 1600,
  defenseCount: 40,
  defenseLoss: 1300,
  netTrophyChange: 300,
  attackStars: { "0": 0, "1": 0, "2": 20, "3": 20 },
  defenseStars: { "0": 20, "1": 20, "2": 0, "3": 0 },
  attackStarsUnknown: 0,
  defenseStarsUnknown: 0,
  daysObserved: 5,
  daysMissing: Array.from({ length: 23 }, (_, index) => index + 1),
  coverageState: "partial",
  unresolvedFlags: ["missing_days"],
  dailyEntries: [DAY],
  publishedAt: "2026-10-05T05:08:00Z",
  source: "tracked_summary",
  officialHistory: null,
};

const PLAYER = playerPage({ observedAt: "2026-10-05T05:10:00Z", trophies: 5000 });

const CURRENT_LINK = '<option value="">This Season</option>';

// The names in the Season menu, or none when there is no menu.
function seasonOptions(html: string) {
  const menu = html.match(/<select name="season"[^>]*>(.*?)<\/select>/)?.[1] ?? "";
  return [...menu.matchAll(/<option[^>]*>(.*?)<\/option>/g)].map(([, name]) => name);
}

async function loadAndRender(
  client: Record<string, unknown>,
  season: string | null,
  day?: string,
) {
  mocks.createPythonClient.mockReturnValue(client);
  const params = new URLSearchParams({
    ...(season !== null && { season }),
    ...(day !== undefined && { day }),
  });
  const search = params.size === 0 ? "" : `?${params}`;
  const request = new Request(`https://clashlens.example/players/%232PP${search}`);
  const data = await playerLoader({ request, params: { tag: TAG } } as never);
  const handler = createStaticHandler([
    { path: "/players/:tag", Component: PlayerRoute, loader: () => data },
  ]);
  const context = await handler.query(request);
  if (context instanceof Response) throw new Error("unexpected route response");
  const router = createStaticRouter(handler.dataRoutes, context);
  return renderToString(createElement(StaticRouterProvider, { router, context }))
    .replace(/<script[\s\S]*?<\/script>/g, "")
    .replace(/<!-- -->/g, "");
}

const missing = () => Promise.reject(new PythonApiError(404, { error: "missing" }));
const failed = () => Promise.reject(new PythonApiError(503, { error: "unavailable" }));

// Day `number` of the September Season, or of October's after Day 28.
const legendDay = (number: number): RankedDaySummary => {
  const start = Date.parse("2026-09-07T05:00:00Z") + (number - 1) * 86_400_000;
  return {
    dayNumber: number > 28 ? number - 28 : number,
    label: "Ranked day",
    start: `${new Date(start).toISOString()}`,
    end: `${new Date(start + 86_400_000).toISOString()}`,
    seasonId: null,
    presentation: VERIFIED,
    displayEnd: UNKNOWN_END,
    state: number > 28 ? "Live" : "Complete",
    offense: { attacks: 0, threeStars: 0, trophyGain: 0 },
    defense: { defenses: 0, threeStarsAgainst: 0, trophyLoss: 0 },
    trophyChange: 0,
    offenseEvents: [],
    defenseEvents: [],
    completeness: { state: "complete", reason: "Complete" },
  };
};

describe("Daily Legend log days", () => {
  const ended = [28, 27, 26, 25, 24].map(legendDay);
  const septemberSeason = {
    id: SEASON,
    anchor: "2026-09-07T05:00:00Z",
    currentDayNumber: 28,
    dayCount: 28,
    end: "2026-10-05T05:00:00Z",
    initialTrophies: 5000,
    anchorSource: "official_league_history",
    anchorObservedAt: "2026-09-07T05:10:00Z",
  } as const;

  it.each([
    ["no saved Season", null, [legendDay(29), ...ended]],
    ["an expired Season anchor", septemberSeason, ended],
  ])("keeps only the current Season's days with %s", (_, season, recentDays) => {
    const history = selectPlayerHistory({
      ...PLAYER,
      season,
      currentDay: null,
      recentDays,
      seasonDays: [],
      ...logFacts(season === null ? [legendDay(29)] : [], season === null ? [1] : []),
    });
    expect(history.map(({ seasonDay }) => seasonDay)).toEqual(
      season === null ? ["Day 1"] : [],
    );
  });

  it("keeps the saved Season's days before its Reset", () => {
    const history = selectPlayerHistory({
      ...PLAYER,
      season: septemberSeason,
      currentDay: null,
      recentDays: ended,
      ...logFacts(
        ended,
        ended.map((day) => day.dayNumber!),
      ),
    });
    expect(history.map(({ seasonDay }) => seasonDay)).toEqual([
      "Day 28",
      "Day 27",
      "Day 26",
      "Day 25",
      "Day 24",
    ]);
  });

  it.each([
    ["on its last day", "2026-10-05T04:00:00Z", "2026-10-04T05:00:00Z", 28],
    ["the day before", "2026-10-04T04:00:00Z", "2026-10-03T05:00:00Z", 27],
  ])(
    "drops the ended Season's days once the device clock passes Reset, loaded %s",
    async (_, loadedAt, dayStart, dayNumber) => {
      mocks.getPlayerLookup
        .mockReset()
        .mockResolvedValue({ tag: TAG, state: "tracking" });
      const client = {
        getPlayer: vi.fn().mockResolvedValue({
          ...PLAYER,
          calendar: {
            ...PLAYER.calendar,
            as_of: loadedAt,
            day_start: dayStart,
            day_end: new Date(Date.parse(dayStart) + 86_400_000)
              .toISOString()
              .replace(".000Z", "Z"),
            season_start: "2026-09-07T05:00:00Z",
            season_end: "2026-10-05T05:00:00Z",
            day_number: dayNumber,
          },
          profile: {
            ...PLAYER.profile,
            freshness: { ...PLAYER.profile.freshness, observedAt: loadedAt },
          },
          season: septemberSeason,
          recentDays: ended,
          ...logFacts(
            ended,
            ended.map((day) => day.dayNumber!),
          ),
        }),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
      };
      expect(await loadAndRender(client, null)).toContain("Day 28");

      // A sleeping device wakes after Reset, before the page's data is reread.
      let wall = Date.parse(loadedAt);
      const clock = vi
        .spyOn(Date, "now")
        .mockImplementation(() => (wall += 30 * 3_600_000));
      try {
        const html = await loadAndRender(client, null);
        for (const number of [24, 25, 26, 27, 28])
          expect(html).not.toContain(`Day ${number}`);
      } finally {
        clock.mockRestore();
      }
    },
  );
});

describe("Daily Legend log fold", () => {
  // Days 15 to 28 of the September Season, read an hour before its last Reset.
  const client = () => {
    mocks.getPlayerLookup.mockReset().mockResolvedValue({ tag: TAG, state: "tracking" });
    return {
      getPlayer: vi.fn().mockResolvedValue({
        ...PLAYER,
        profile: {
          ...PLAYER.profile,
          freshness: {
            ...PLAYER.profile.freshness,
            observedAt: "2026-10-05T04:00:00Z",
          },
        },
        season: {
          id: SEASON,
          anchor: "2026-09-07T05:00:00Z",
          currentDayNumber: 28,
          dayCount: 28,
          end: "2026-11-02T05:00:00Z",
          initialTrophies: 5000,
          anchorSource: "official_league_history",
          anchorObservedAt: "2026-09-07T05:10:00Z",
        },
        recentDays: Array.from({ length: 14 }, (_, index) => legendDay(28 - index)),
        ...logFacts(
          Array.from({ length: 14 }, (_, index) => legendDay(28 - index)),
          Array.from({ length: 14 }, (_, index) => 28 - index),
        ),
      }),
      getPlayerSeasons: vi.fn().mockResolvedValue([]),
    };
  };
  const fold = (html: string) => html.match(/<details class="log-older"[^>]*>/)?.[0];

  it("shows the latest seven days and keeps every older day one tap away", async () => {
    const html = await loadAndRender(client(), null);
    expect(fold(html)).toBe('<details class="log-older">');
    expect(html).toContain("Show all 14 days");
    const at = (text: string) => html.indexOf(text);
    expect(at("<small>Day 22</small>")).toBeLessThan(at("log-older"));
    expect(at("log-older")).toBeLessThan(at("<small>Day 21</small>"));
    for (let number = 15; number <= 28; number += 1)
      expect(html).toContain(`<small>Day ${number}</small>`);
  });

  it("opens the fold for a linked older day", async () => {
    // Day 15 began on 21 Sep.
    const html = await loadAndRender(client(), null, "2026-09-21");
    expect(fold(html)).toBe('<details class="log-older" open="">');
    expect(html).toContain('id="legend-day-2026-09-21" open=""');
  });
});

describe("past-Season view", () => {
  beforeEach(() => {
    mocks.createPythonClient.mockReset();
    mocks.getPlayerLookup.mockReset().mockResolvedValue({ tag: TAG, state: "tracking" });
  });

  it.each([
    ["official_league_history", null, "Not published yet"],
    ["official_league_history", 180, "#180"],
    ["tracked_summary", null, "Not published yet"],
    ["tracked_summary", 1340, "#1,340"],
  ] as const)(
    "shows %s official placement %s as the final rank",
    async (source, finalPlacement, expected) => {
      const html = await loadAndRender(
        {
          getPlayer: vi.fn().mockResolvedValue(PLAYER),
          getPlayerSeasons: vi.fn().mockResolvedValue([]),
          getPlayerSeason: vi.fn().mockResolvedValue({
            ...SUMMARY,
            source,
            // Clash Lens's own board rank is never the final rank.
            finalRank: 183,
            officialHistory: {
              observedAt: "2026-10-05T05:08:00Z",
              eodTrophies: 5812,
              finalPlacement,
            },
          }),
        },
        SEASON,
      );
      expect(html).toMatch(new RegExp(`<dt>Final rank</dt><dd[^>]*>${expected}</dd>`));
      expect(html).not.toContain(">183<");
      expect(html).toContain("<dt>Final trophies</dt><dd>5,812</dd>");
      if (source === "tracked_summary") {
        expect(html).toContain("<small>Trophy change</small>");
        // "Net" names each day in the Daily log, not the Season's total.
        expect(html).not.toContain("<small>Net</small>");
      }
    },
  );

  it("says a partial Season with every day saved isn't all confirmed, not 0 missing", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn().mockResolvedValue({
          ...SUMMARY,
          daysObserved: 28,
          daysMissing: [],
          unresolvedFlags: [],
        }),
      },
      SEASON,
    );
    expect(html).toContain(
      '<p class="season-summary-meta" aria-live="polite">All 28 days saved, not all confirmed</p>',
    );
    expect(html).not.toContain("of 28 days missing");
  });

  it("says a partial total is missing 23 of 28 days in one short line", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn().mockResolvedValue(SUMMARY),
      },
      SEASON,
    );
    expect(html).toContain(
      '<p class="season-summary-meta" aria-live="polite">23 of 28 days missing</p>',
    );
    expect(html).toContain("50.0%<small>20 of 40</small>");
    expect(html).toMatch(/Offense per day<\/dt><dd>\+320</);
    expect(html).toMatch(/Defense per day<\/dt><dd>−260</);
    expect(html).toContain("<dt>Per attack</dt><dd>+40.0</dd>");
    expect(html).toContain("<dt>Per defense</dt><dd>−32.5</dd>");
    expect(html).not.toContain("Trophies lost");
    expect(html).not.toContain("Stars unknown");
    expect(html).toContain('title="Recorded attacks minus recorded defenses, without');
    // The day's -30 trophy change stays apart from its +10 recorded battle net.
    expect(html).toMatch(/change<\/small><strong[^>]*>−30<.*battle net<\/dt><dd>\+10</s);
  });

  it("ends a Season left after Day 14 on its last Legend I total", async () => {
    // In Legend I for the first two weeks, then dropped at the Monday Reset.
    const start = Date.parse("2026-09-07T05:00:00Z");
    const entries = Array.from({ length: 14 }, (_, index) => ({
      ...DAY,
      dayNumber: index + 1,
      start: new Date(start + index * 86_400_000).toISOString(),
      startTrophies: 5000 - index * 6,
      endTrophies: 4994 - index * 6,
      netChange: -6,
    }));
    const week = (offset: number, league: "legend_i" | "below_legend_i") => ({
      start: new Date(start + offset * 7 * 86_400_000).toISOString(),
      league,
      entry: league === "legend_i" ? ("stayed" as const) : null,
    });
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn().mockResolvedValue({
          ...SUMMARY,
          daysObserved: 14,
          daysMissing: Array.from({ length: 14 }, (_, index) => index + 15),
          endTrophies: null,
          dailyEntries: entries,
          seasonShape: {
            seasonStart: start,
            today: 29,
            kinds: [...Array(14).fill("legend"), ...Array(14).fill("outside")],
            runs: [{ first: 1, last: 14, signedUp: 1, promoted: false, dropped: true }],
            partial: true,
            outsideNow: false,
            legendDays: { expected: 14, saved: 14 },
            lastLegendDay: entries[13],
          },
          seasonWeeks: [
            week(0, "legend_i"),
            week(1, "legend_i"),
            week(2, "below_legend_i"),
            week(3, "below_legend_i"),
          ],
        }),
      },
      SEASON,
    );
    // Days outside Legend I are not missing, and a player who left has no
    // final placement: the page says when they left and what they left on.
    expect(html).toContain(
      '<p class="season-summary-meta" aria-live="polite">14 Legend I days</p>',
    );
    expect(html).not.toContain("of 28 days missing");
    expect(html).toMatch(/<dt>Final rank<\/dt><dd[^>]*>Left Legend I after Day 14<\/dd>/);
    expect(html).toContain("<dt>Last Legend I trophies</dt><dd>4,916</dd>");
    expect(html).toContain("Days 1–14 · dropped to Legend II at the Mon 21 Sep Reset");
    expect(html).toContain("Mon 21 Sep – Sun 4 Oct · Not in Legend I, not tracked");
  });

  it("averages over played days only, leaving out quiet days and days before sign-up", async () => {
    const quiet = {
      ...DAY,
      attacks: 0,
      defenses: 0,
      attackGain: 0,
      defenseLoss: 0,
    };
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn().mockResolvedValue({
          ...SUMMARY,
          daysObserved: 6,
          summaryStatistics: {
            attack: { perDay: 1600 / 3, perBattle: 40 },
            defense: { perDay: 1300 / 3, perBattle: 32.5 },
          },
          dailyEntries: [
            { ...quiet, dayNumber: 23, flags: ["not_enrolled"] },
            DAY,
            { ...DAY, dayNumber: 25, flags: ["player_not_eligible"] },
            { ...DAY, dayNumber: 26 },
            {
              ...quiet,
              dayNumber: 27,
              flags: ["missing_start_baseline", "player_not_eligible"],
            },
            { ...quiet, dayNumber: 28 },
          ],
        }),
      },
      SEASON,
    );
    // 1,600 attack trophies and 1,300 defense trophies over the 3 played
    // days; the 3 quiet days, before sign-up or not, are left out.
    expect(html).toMatch(/Offense per day<\/dt><dd>\+533</);
    expect(html).toMatch(/Defense per day<\/dt><dd>−433</);
    expect(html).toContain("<dt>Per attack</dt><dd>+40.0</dd>");
  });

  it("shows each day's Reset rank, or Unknown when the board lacks the player", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn().mockResolvedValue({
          ...SUMMARY,
          dailyEntries: [
            { ...DAY, dayNumber: 25, resetRank: 2 },
            { ...DAY, resetRank: 1042 },
            { ...DAY, dayNumber: 23 },
          ],
        }),
      },
      SEASON,
    );
    expect(html).toContain("<span>Reset rank</span>");
    // Each day's row says its Reset rank on a rank plate, or Unknown.
    expect(html).toContain(
      '<small>Reset rank</small><strong class="rank-mark">1,042</strong>',
    );
    expect(html).toMatch(/Reset rank<\/small><strong class="stat-unavailable">Unknown</);
    // A climb from the day before shows under the rank; a top-3 finish gets its podium plate.
    expect(html).toMatch(
      /data-podium-rank="2"><small>Reset rank<\/small><strong class="rank-mark">2<\/strong><span class="log-rank-move score-positive"><span aria-hidden="true"><span class="rank-move-arrow">▲<\/span>1,040<\/span><span class="sr-only">, up 1,040 since the day before</,
    );
  });

  it("keeps a saved day Verified when its Reset reading matched exactly", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn().mockResolvedValue({
          ...SUMMARY,
          dailyEntries: [
            {
              ...DAY,
              confidence: "exact",
              presentation: { ...VERIFIED, battle_net: 10 },
            },
          ],
        }),
      },
      SEASON,
    );
    expect(html).toContain('title="Verified"');
    expect(html).toContain(
      "<strong>Verified.</strong> A reading from the game confirmed",
    );
    expect(html).not.toContain('title="Calculated"');
  });

  it("shows an unknown total as Unknown", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn().mockResolvedValue({
          ...SUMMARY,
          netTrophyChange: null,
          dailyEntries: [{ ...DAY, netChange: null }],
        }),
      },
      SEASON,
    );
    expect(html).toMatch(/Trophy change<\/small><strong class="score-neutral">Unknown</);
  });

  it("uses the supplied Season-list bounds in a summary error", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([
          {
            seasonId: SEASON,
            seasonStart: "2025-12-29T05:00:00Z",
            seasonEnd: "2026-01-26T05:00:00Z",
            dayCount: 28,
            lastDayStart: "2026-01-25T05:00:00Z",
            coverageState: "partial",
            daysObserved: 0,
            daysMissing: 28,
            source: "tracked_summary",
            officialHistory: null,
          },
        ]),
        getPlayerSeason: vi.fn(failed),
      },
      SEASON,
    );
    expect(html).toContain("Results for 29 Dec 2025 – 25 Jan 2026 are unavailable.");
  });

  it("keeps the current Season when the Season list fails", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn(failed),
        getPlayerSeason: vi.fn().mockResolvedValue(SUMMARY),
      },
      SEASON,
    );
    expect(html).toContain(CURRENT_LINK);
    expect(html).toContain("Season history could not be loaded.");
    expect(html).toContain(`href="/players/%232PP?season=${SEASON}">Try again</a>`);
    expect(html).toContain(">−30</strong>");
  });

  it.each([
    ["the summary is missing", vi.fn(missing)],
    ["no summary or error came back", vi.fn().mockResolvedValue(null)],
  ])(
    "keeps the current Season with an unavailable profile when %s",
    async (_, getPlayerSeason) => {
      const html = await loadAndRender(
        { getPlayer: vi.fn(missing), getPlayerSeasons: vi.fn(failed), getPlayerSeason },
        SEASON,
      );
      // Without a saved profile the page has no time to date this Season by.
      expect(html).toContain('<option value="">This Season</option>');
      expect(html).toContain("Results for 7 Sep – 4 Oct 2026 are unavailable.");
      expect(html).not.toContain("Saved Legend history");
    },
  );

  it.each([
    ["available", PLAYER],
    ["unavailable", null],
  ])(
    "shows a retryable Season-list failure with current profile %s",
    async (_, player) => {
      const client = {
        getPlayer: vi.fn().mockResolvedValue(player),
        getPlayerSeasons: vi.fn().mockImplementation(failed),
        getPlayerSeason: vi.fn(),
      };
      const html = await loadAndRender(client, null);
      expect(html).toContain("Season history could not be loaded.");
      expect(html).toContain('href="/players/%232PP">Try again</a>');
      if (player) expect(html).toContain("Nova");

      client.getPlayerSeasons.mockResolvedValue([]);
      const recoveredHtml = await loadAndRender(client, null);
      expect(recoveredHtml).not.toContain("Season history could not be loaded.");
      expect(seasonOptions(recoveredHtml)).toEqual(player ? ["This Season"] : []);
    },
  );

  it("offers only the current Season on the current page when the list is empty", async () => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([]),
        getPlayerSeason: vi.fn(),
      },
      null,
    );
    expect(seasonOptions(html)).toEqual(["This Season"]);
  });

  it.each([false, true])("shows sweep-only finishes when enabled: %s", async (on) => {
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn().mockResolvedValue([
          {
            seasonId: SEASON,
            seasonStart: "2026-09-07T05:00:00Z",
            seasonEnd: "2026-10-05T05:00:00Z",
            dayCount: 28,
            daysObserved: 0,
            daysMissing: 28,
            coverageState: "partial",
            source: "official_league_history",
            ...(on && { showFinish: true }),
            officialHistory: {
              observedAt: "2026-10-05T05:34:00Z",
              eodTrophies: 5418,
              finalPlacement: 208,
            },
          },
        ]),
      },
      null,
    );
    expect(seasonOptions(html)).toEqual(
      on ? ["This Season", "7 Sep – 4 Oct 2026"] : ["This Season"],
    );
  });

  it("lists past Seasons newest first, whatever order they arrive in", async () => {
    const tracked = (seasonId: string, seasonStart: string, seasonEnd: string) => ({
      seasonId,
      seasonStart,
      seasonEnd,
      lastDayStart: null,
      dayCount: 28,
      coverageState: "complete",
      daysObserved: 28,
      daysMissing: 0,
      source: "tracked_summary",
      officialHistory: null,
    });
    const html = await loadAndRender(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        // As production sent them: a Season without a saved start came last.
        getPlayerSeasons: vi
          .fn()
          .mockResolvedValue([
            tracked("1791176400", "2026-10-05T05:00:00Z", "2026-11-02T05:00:00Z"),
            tracked("1793595600", "2026-11-02T05:00:00Z", "2026-11-30T05:00:00Z"),
            tracked(SEASON, "2026-09-07T05:00:00Z", "2026-10-05T05:00:00Z"),
          ]),
        getPlayerSeason: vi.fn(),
      },
      null,
    );
    expect(seasonOptions(html)).toEqual([
      "This Season",
      "2 Nov – 29 Nov 2026",
      "5 Oct – 1 Nov 2026",
      "7 Sep – 4 Oct 2026",
    ]);
  });

  // Day 1 of the Season starting 5 Oct, after the September Season ended.
  const newSeasonClient = () => {
    const today = legendDay(29);
    const ended = [28, 27, 26, 25, 24].map(legendDay);
    const ref = { coverageState: "partial", daysObserved: 5, daysMissing: 23 } as const;
    return {
      getPlayer: vi.fn().mockResolvedValue({
        ...PLAYER,
        season: {
          id: "1791176400",
          anchor: "2026-10-05T05:00:00Z",
          currentDayNumber: 1,
          dayCount: 28,
          end: "2026-11-02T05:00:00Z",
          initialTrophies: 5000,
          anchorSource: "official_league_history",
          anchorObservedAt: "2026-10-05T05:10:00Z",
        },
        currentDay: today,
        recentDays: [today, ...ended],
        seasonDays: [today],
        ...logFacts([today], [1]),
      }),
      getPlayerSeasons: vi.fn().mockResolvedValue([
        // The Season ending 7 Sep has only the game's result, no Clash Lens days.
        {
          ...ref,
          seasonId: "1786338000",
          daysObserved: 0,
          daysMissing: 28,
          source: "official_league_history",
          officialHistory: { observedAt: "2026-09-07T06:00:00Z", eodTrophies: 5600 },
        },
        {
          ...ref,
          seasonId: SEASON,
          seasonStart: "2026-09-07T05:00:00Z",
          seasonEnd: "2026-10-05T05:00:00Z",
          dayCount: 28,
          lastDayStart: "2026-10-04T05:00:00Z",
          source: "tracked_summary",
          officialHistory: null,
        },
      ]),
      getPlayerSeason: vi.fn().mockResolvedValue({
        ...SUMMARY,
        dailyEntries: ended.map((day) => ({
          ...DAY,
          dayNumber: day.dayNumber,
          start: day.start,
        })),
      }),
      // An ended day's saved battles: none unless a test saves some.
      getPlayerDay: vi.fn(
        async (_tag: string, day: string): Promise<SavedDayBattles> => ({
          day,
          offenseEvents: [],
          defenseEvents: [],
          armyUnits: {},
        }),
      ),
    };
  };

  it("keeps only the new Season's Day 1 in the log and the ended Season in Seasons", async () => {
    const client = newSeasonClient();
    const current = (await loadAndRender(client, null)).replace(/<[^>]*>/g, " ");
    expect(current).toContain("Day 1");
    for (const hidden of ["Day 24", "Day 28", "30 Sep 2026"])
      expect(current).not.toContain(hidden);
    expect(current).toMatch(/Season\s+This Season\s+7 Sep – 4 Oct 2026/);
    // The ended Season's last day is only the end of its name in the menu.
    expect(current.match(/4 Oct 2026/g)).toHaveLength(1);
    expect(current).not.toContain("7 Sep 2026");

    const past = await loadAndRender(client, SEASON);
    for (const number of [24, 25, 26, 27, 28])
      expect(past).toContain(`<small>Day ${number}</small><span class="day-mark`);
    expect(past).toContain(
      `<option value="${SEASON}" selected="">7 Sep – 4 Oct 2026</option>`,
    );
  });

  // A client whose player has one saved attack on the ended Season's last day.
  const lastDayBattleClient = async () => {
    const client = newSeasonClient();
    const [today, lastDay, ...older] = await client
      .getPlayer()
      .then((player: PlayerPage) => player.recentDays);
    const battle = {
      battleId: "last-day-attack",
      battleTimestamp: "2026-10-05T04:58:00Z",
      opponent: { tag: "#9GJ", name: "Rival" },
      destructionPercentage: 100,
      stars: 3,
      trophyChange: 40,
      perspectiveDisagreement: false,
      armyShareCode: null,
    };
    client.getPlayer.mockResolvedValue({
      ...(await client.getPlayer()),
      recentDays: [today, { ...lastDay, offenseEvents: [battle] }, ...older],
    });
    client.getPlayerDay.mockImplementation(async (_tag: string, day: string) => ({
      day,
      offenseEvents: day === "2026-10-04" ? [battle] : [],
      defenseEvents: [],
      armyUnits: {},
    }));
    return client;
  };

  it("opens an ended Season's day link at the day, with its battles, at the linked address", async () => {
    const client = await lastDayBattleClient();
    // The bot's link form: no Season named, and a #battle- part the server never sees.
    const html = await loadAndRender(client, null, "2026-10-04");
    expect(client.getPlayerSeason).toHaveBeenCalledWith(TAG, SEASON);
    expect(client.getPlayerDay).toHaveBeenCalledWith(TAG, "2026-10-04");
    expect(html.match(/aria-current="date"/g)).toHaveLength(1);
    expect(html).toMatch(
      /id="legend-day-2026-10-04" aria-current="date" open=""><summary.*?<small>Day 28</,
    );
    expect(html).toContain(
      `<option value="${SEASON}" selected="">7 Sep – 4 Oct 2026</option>`,
    );
    // The battle sits in its opened day, as the current Season's log shows it,
    // not again in a section of its own.
    const day = html.split('id="legend-day-2026-10-04"')[1].split("</details>")[0];
    expect(day).toContain('id="battle-last-day-attack"');
    expect(day).toContain("Attacks <span>gained</span>");
    expect(day).toContain("8 of 8 recorded");
    expect(html).not.toContain("Battles on 4 Oct 2026");
    expect(html.match(/id="battle-last-day-attack"/g)).toHaveLength(1);
    expect(html).toContain("/players/%239GJ?day=2026-10-04#battle-last-day-attack");
    // With no army the battle has nothing to open: no button, and its name is
    // the link to their log.
    const row = html.split('id="battle-last-day-attack"')[1].split("</li>")[0];
    expect(row).not.toContain("battle-toggle");
    expect(row).toMatch(
      /<a class="battle-name"[^>]*href="\/players\/%239GJ\?day=2026-10-04#/,
    );
    expect(html).not.toContain("Daily Legend log");
  });

  it("reads a linked ended-Season day while the player's own page is still loading", async () => {
    const client = await lastDayBattleClient();
    const player = await client.getPlayer();
    let answer: (page: PlayerPage) => void = () => {};
    client.getPlayer.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const page = loadAndRender(client, null, "2026-10-04");
    await vi.waitFor(() => {
      expect(client.getPlayerSeason).toHaveBeenCalledWith(TAG, SEASON);
      expect(client.getPlayerDay).toHaveBeenCalledWith(TAG, "2026-10-04");
    });
    answer(player);
    expect(await page).toContain('id="battle-last-day-attack"');
  });

  it("shows a linked ended-Season day's saved battles when the Season has no summary", async () => {
    // A Partial last day leaves the Season without a summary, so no Season is chosen.
    const client = await lastDayBattleClient();
    client.getPlayerSeasons.mockResolvedValue([]);
    const html = await loadAndRender(client, null, "2026-10-04");
    expect(client.getPlayerSeason).not.toHaveBeenCalled();
    expect(html).toContain("Battles on 4 Oct 2026");
    expect(html.match(/id="battle-last-day-attack"/g)).toHaveLength(1);
    expect(html).toContain("Daily Legend log");
    expect(html).not.toContain("No saved Legend log");
  });

  it("opens a linked ended-Season day with its saved battles once the latest 28 days pass it", async () => {
    const client = await lastDayBattleClient();
    const player: PlayerPage = await client.getPlayer();
    // The player page's 28 latest days no longer hold the linked day.
    client.getPlayer.mockResolvedValue({
      ...player,
      recentDays: player.recentDays.filter(
        ({ start }) => !start.startsWith("2026-10-04"),
      ),
    });
    const html = await loadAndRender(client, SEASON, "2026-10-04");
    const day = html.split('id="legend-day-2026-10-04"')[1].split("</details>")[0];
    expect(day).toContain('id="battle-last-day-attack"');
    expect(day).toContain("/players/%239GJ?day=2026-10-04#battle-last-day-attack");
    expect(html).not.toContain("no longer shown");
  });

  it("says in one line when a linked ended-Season day has no saved battles", async () => {
    const html = await loadAndRender(newSeasonClient(), null, "2026-10-03");
    const day = html.split('id="legend-day-2026-10-03"')[1].split("</details>")[0];
    expect(day).toContain("No attacks or defenses were saved for this day.");
    expect(day).not.toContain("battle-row");
    expect(html).not.toContain("Battles on");
  });

  it("reads no day's battles with an ended Season, only when a day opens", async () => {
    const client = await lastDayBattleClient();
    const html = await loadAndRender(client, SEASON);
    expect(client.getPlayerDay).not.toHaveBeenCalled();
    expect(html).not.toContain("battle-row");
    // Every day stays folded, with its battles one tap away.
    expect(html).not.toMatch(/class="log-day"[^>]*open=""/);
    expect(html.match(/Show attacks and defenses/g)).toHaveLength(5);
  });

  it("shows no battles for a linked ended-Season day the Season table lacks", async () => {
    const html = await loadAndRender(newSeasonClient(), SEASON, "2026-09-15");
    expect(html).not.toContain("Battles on");
  });

  it("says when an ended Season has no saved log for the linked day", async () => {
    const html = await loadAndRender(newSeasonClient(), SEASON, "2026-09-15");
    expect(html).toContain("No saved Legend log for 15 Sep 2026.");
    expect(html).not.toContain('aria-current="date"');
    expect(html).toContain("<small>Day 28</small>");
  });

  it("opens a current Season day link in the Daily Legend log", async () => {
    const html = await loadAndRender(newSeasonClient(), null, "2026-10-05");
    expect(html).toContain('id="legend-day-2026-10-05" open=""');
    expect(html).toContain("Daily Legend log");
    expect(html).not.toContain("No saved Legend log");
  });

  it("keeps the no-log message for a day outside every tracked Season", async () => {
    // 20 Aug falls in the Season with only the game's result, not Clash Lens days.
    const html = await loadAndRender(newSeasonClient(), null, "2026-08-20");
    expect(html).toContain("No saved Legend log for 20 Aug 2026.");
    expect(html).toContain("Daily Legend log");
  });
});
