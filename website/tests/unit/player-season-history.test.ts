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
  };
});
import { describe, expect, it, vi } from "vitest";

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
  RankedDaySummary,
  SummarizedSeasonRef,
} from "../../app/lib/contracts";
import { selectPlayerHistory, trackedSeasons } from "../../app/lib/player-lookup-text";
import { loader as playerLoader } from "../../app/pages/data/player.server";
import { PythonApiError } from "../../app/services/python-response.server";
const TAG = "#2PP";
const SEASON = "1788757200";

const PLAYER = playerPage({ observedAt: "2026-10-05T05:10:00Z", trophies: 5000 });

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
});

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

describe("past-Season data", () => {
  type Client = {
    getPlayer: ReturnType<typeof vi.fn>;
    getPlayerSeasons: ReturnType<typeof vi.fn>;
    getPlayerSeason: ReturnType<typeof vi.fn>;
  };

  async function loadData(client: Client, season: string | null, day?: string) {
    mocks.createPythonClient.mockReturnValue(client);
    mocks.getPlayerLookup.mockResolvedValue(null);
    const params = new URLSearchParams({
      ...(season !== null && { season }),
      ...(day !== undefined && { day }),
    });
    const search = params.size === 0 ? "" : `?${params}`;
    const request = new Request(`https://clashlens.example/players/%232PP${search}`);
    return playerLoader({ request, params: { tag: TAG } } as never);
  }

  const missing = () => Promise.reject(new PythonApiError(404, { error: "missing" }));
  const failed = () => Promise.reject(new PythonApiError(503, { error: "unavailable" }));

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
    };
  };

  it("keeps the current Season and the asked Season when the Season list fails", async () => {
    const data = await loadData(
      {
        getPlayer: vi.fn().mockResolvedValue(PLAYER),
        getPlayerSeasons: vi.fn(failed),
        getPlayerSeason: vi.fn().mockResolvedValue(SUMMARY),
      },
      SEASON,
    );
    expect(data.seasonsError).not.toBeNull();
    expect(data.seasons).toEqual([]);
    expect(data.player?.tag).toBe(TAG);
    expect(data.selectedSeason).toBe(SEASON);
    expect(data.historical?.netTrophyChange).toBe(300);
    expect(data.historical?.dailyEntries[0]?.netChange).toBe(-30);
  });

  it.each([
    ["the summary is missing", vi.fn(missing), true],
    ["no summary or error came back", vi.fn().mockResolvedValue(null), false],
  ])(
    "keeps the asked Season with an unavailable profile when %s",
    async (_, getPlayerSeason, errored) => {
      const data = await loadData(
        { getPlayer: vi.fn(missing), getPlayerSeasons: vi.fn(failed), getPlayerSeason },
        SEASON,
      );
      expect(data.player).toBeNull();
      expect(data.selectedSeason).toBe(SEASON);
      expect(data.historical).toBeNull();
      expect(data.historicalError !== null).toBe(errored);
    },
  );

  it.each([
    ["available", PLAYER],
    ["unavailable", null],
  ])(
    "reads the Season list again after it fails, with current profile %s",
    async (_, player) => {
      const client = {
        getPlayer: vi.fn().mockResolvedValue(player),
        getPlayerSeasons: vi.fn().mockImplementation(failed),
        getPlayerSeason: vi.fn(),
      };
      const broken = await loadData(client, null);
      expect(broken.seasonsError).not.toBeNull();
      expect(broken.player?.profile.name ?? null).toBe(player?.profile.name ?? null);
      client.getPlayerSeasons.mockResolvedValue([]);
      const recovered = await loadData(client, null);
      expect(recovered.seasonsError).toBeNull();
      expect(recovered.seasons).toEqual([]);
      expect(client.getPlayerSeason).not.toHaveBeenCalled();
    },
  );

  it("lists past Seasons newest first, whatever order they arrive in", () => {
    const tracked = (seasonId: string, seasonStart: string, seasonEnd: string) =>
      ({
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
      }) as SummarizedSeasonRef;
    // As production sent them: a Season without a saved start came last.
    const seasons = [
      tracked("1791176400", "2026-10-05T05:00:00Z", "2026-11-02T05:00:00Z"),
      tracked("1793595600", "2026-11-02T05:00:00Z", "2026-11-30T05:00:00Z"),
      tracked(SEASON, "2026-09-07T05:00:00Z", "2026-10-05T05:00:00Z"),
      { ...tracked("1786338000", "", ""), source: "official_league_history" as const },
    ];
    expect(trackedSeasons(seasons).map(({ seasonId }) => seasonId)).toEqual([
      "1793595600",
      "1791176400",
      SEASON,
    ]);
  });

  it("keeps only the new Season's Day 1 in the log and the ended Season in Seasons", async () => {
    const client = newSeasonClient();
    const current = await loadData(client, null);
    expect(selectPlayerHistory(current.player).map(({ seasonDay }) => seasonDay)).toEqual(
      ["Day 1"],
    );
    expect(trackedSeasons(current.seasons).map(({ seasonId }) => seasonId)).toEqual([
      SEASON,
    ]);
    expect(current.selectedSeason).toBeNull();
    const past = await loadData(client, SEASON);
    expect(past.selectedSeason).toBe(SEASON);
    expect(past.historical?.dailyEntries.map(({ dayNumber }) => dayNumber)).toEqual([
      28, 27, 26, 25, 24,
    ]);
  });

  it("opens an ended Season's day link in that Season, at the linked address", async () => {
    const client = newSeasonClient();
    // The bot's link form: no Season named, and a #battle- part the server never sees.
    const data = await loadData(client, null, "2026-10-04");
    expect(client.getPlayerSeason).toHaveBeenCalledTimes(1);
    expect(client.getPlayerSeason).toHaveBeenCalledWith(TAG, SEASON);
    expect(data.selectedSeason).toBe(SEASON);
    expect(data.historical?.seasonId).toBe(SEASON);
    // The day's battles still come from the player page.
    expect(
      data.player?.recentDays.some(({ start }) => start.startsWith("2026-10-04")),
    ).toBe(true);
  });

  it("keeps a linked ended-Season day on this Season's page when that Season has no summary", async () => {
    // A Partial last day leaves the Season without a summary, so no Season is chosen.
    const client = newSeasonClient();
    client.getPlayerSeasons.mockResolvedValue([]);
    const data = await loadData(client, null, "2026-10-04");
    expect(client.getPlayerSeason).not.toHaveBeenCalled();
    expect(data.selectedSeason).toBeNull();
    expect(data.historical).toBeNull();
  });

  it("chooses no ended Season for a day outside every tracked Season", async () => {
    // 20 Aug falls in the Season with only the game's result; 5 Oct is this Season.
    for (const day of ["2026-08-20", "2026-10-05"]) {
      const client = newSeasonClient();
      const data = await loadData(client, null, day);
      expect(client.getPlayerSeason).not.toHaveBeenCalled();
      expect(data.selectedSeason).toBeNull();
    }
  });
});
