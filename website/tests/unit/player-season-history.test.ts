import { playerPage } from "../fixtures/player-route-data";
import { logFacts, UNKNOWN_END, VERIFIED } from "../fixtures/player-route-data";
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

import type { RankedDaySummary } from "../../app/lib/contracts";
import { selectPlayerHistory } from "../../app/lib/player-lookup-text";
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
