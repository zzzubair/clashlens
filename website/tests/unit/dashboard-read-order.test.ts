import { CALENDAR } from "../fixtures/player-route-data";
const reads = vi.hoisted(() => ({
  getPlayer: vi.fn(),
  getTrackedLeaderboard: vi.fn(),
  getPlayerSeasons: vi.fn(),
  requestJson: vi.fn(),
}));
vi.mock("../../app/services/python-transport.server", () => ({
  requestJson: reads.requestJson,
}));
vi.mock("../../app/services/players.server", () => ({
  getPlayer: reads.getPlayer,
  getPlayerSeasons: reads.getPlayerSeasons,
}));
vi.mock("../../app/services/leaderboard.server", () => ({
  getTrackedLeaderboard: reads.getTrackedLeaderboard,
}));
import { expect, it, vi } from "vitest";

import {
  CARDS_FROM_LOAD,
  cardReads,
  cardRefreshStep,
  outdatedCards,
  readTogether,
  stalledCards,
} from "../../app/components/DashboardState";
import type { LinkedPlayerCard } from "../../app/lib/account-contracts";
import { defaultSettings, type CardId } from "../../app/lib/dashboard";
import type { CardReads } from "../../app/lib/dashboard-cards";
import type { DashboardLoaderData } from "../../app/lib/dashboard-data";
import { readCards, type CardContext } from "../../app/services/dashboard.server";
import type { PythonClient } from "../../app/services/python.server";

const TAG = "#LQ2V8PJ0";
const IDENTITY = { provider: "google", providerSubject: "11223344556677889900" } as const;

it("serves an army-only layout from its army reply even when Today is down", async () => {
  const { ctx } = slowPageContext();
  reads.requestJson.mockReset().mockImplementation(async (path: string) => {
    if (path.includes("/today")) throw new Error("Today down");
    return {
      tag: TAG,
      lens: "defense",
      days: 7,
      calendar: CALENDAR,
      covered_days: [],
      rows: [],
      total: { battles: 0, three_stars: 0, trophies: 0 },
      legends_total: null,
    };
  });
  const card = await readCards(["armies-defense"], ctx, IDENTITY)["armies-defense"];
  expect(card).toMatchObject({ tag: TAG, calendar: CALENDAR, armies: { rows: [] } });
  expect(reads.requestJson).toHaveBeenCalledTimes(1);
});

function serveProjectedPlace(place: number | null) {
  reads.requestJson.mockReset().mockImplementation(async (path: string) => {
    const near = new URL(path, "https://api.test").searchParams.get("projected_rank");
    return path.includes("/incoming-armies")
      ? {
          tag: TAG,
          calendar: CALENDAR,
          target_rank: near === null ? null : Number(near),
          rank_source: near === null ? null : "projected",
          window: null,
          day_start: null,
          day_number: null,
          window_defenses: 0,
          rows: [],
        }
      : {
          tag: TAG,
          calendar: CALENDAR,
          rank_range: { best: 95, worst: 760 },
          projected_rank: place,
          projected_rank_pending: place === null,
          open_defenses: 7,
          automatic_defense_each: 21,
          opponents: [],
          board_computed_at: "2026-10-07T09:05:00+00:00",
        };
  });
}

it("reads Tomorrow's incoming armies near the place Legend day shows, and again while that is worked out", async () => {
  const { client, ctx } = slowPageContext();
  client.getPlayer.mockResolvedValue(null as never);
  const read = async (place: number | null) => {
    serveProjectedPlace(place);
    const cards = readCards(["legend-day", "incoming-armies"], ctx, IDENTITY);
    const legendDay = await cards["legend-day"];
    const armies = await cards["incoming-armies"];
    const paths = reads.requestJson.mock.calls.map(([path]) => path as string);
    return {
      place: legendDay?.projected,
      readAgain: [legendDay, armies].map((card) => card?.boardPending ?? false),
      asked: paths.map((path) => path.split("/").at(-1)),
    };
  };
  expect(await read(null)).toEqual({
    place: null,
    readAgain: [true, true],
    asked: ["today", "incoming-armies"],
  });
  for (const place of [240, 212])
    expect(await read(place)).toEqual({
      place,
      readAgain: [false, false],
      asked: ["today", `incoming-armies?projected_rank=${place}`],
    });
});

it("names one place on both cards when either is added or read again after a battle", async () => {
  const { client, ctx } = slowPageContext();
  client.getPlayer.mockResolvedValue(null as never);
  const read = async (cards: CardId[]) => {
    const answers = readCards(cards, ctx, IDENTITY);
    return Object.fromEntries(
      await Promise.all(
        cards.map(async (card) => [card, await answers[card as keyof CardReads]]),
      ),
    ) as CardReads;
  };
  const places = async (from: CardReads) => [
    (await from["legend-day"])?.projected,
    (await from["incoming-armies"])?.targetRank,
  ];
  const before = {
    ...defaultSettings(),
    layout: ["legend-day", "armies-defense"] as CardId[],
  };
  const after = { ...before, layout: [...before.layout, "incoming-armies"] as CardId[] };
  const armies = { tag: TAG } as unknown as CardReads["armies-defense"];
  const hasView = (card: CardId): card is keyof CardReads => card !== "goal";

  serveProjectedPlace(240);
  const page: CardReads = { ...(await read(["legend-day"])), "armies-defense": armies };
  expect(await places(page)).toEqual([240, undefined]);

  const added = outdatedCards(before, after, page, hasView);
  let state = CARDS_FROM_LOAD;
  for (const [outdated, place] of [
    [added, 212],
    [["incoming-armies"], 198],
    [["legend-day"], 176],
  ] as const) {
    serveProjectedPlace(place);
    state = cardRefreshStep(state, { type: "outdated", cards: [...outdated] });
    const asked = readTogether(state.stale, after.layout);
    state = cardRefreshStep(state, { type: "requested", cards: asked });
    state = cardRefreshStep(state, {
      type: "answered",
      answer: {
        kind: "signed-in",
        selectedTag: TAG,
        cards: await read(asked),
      } as DashboardLoaderData,
      tag: TAG,
    });
    const shown = cardReads(page, state) as CardReads;
    expect(await places(shown)).toEqual([place, place]);
    expect(shown["armies-defense"]).toBe(armies);
  }

  state = cardRefreshStep(state, { type: "outdated", cards: ["incoming-armies"] });
  const asked = readTogether(state.stale, after.layout);
  state = cardRefreshStep(state, { type: "requested", cards: asked });
  state = cardRefreshStep(state, { type: "answered", answer: stalledCards(), tag: TAG });
  const failed = cardReads(page, state) as CardReads;
  expect(failed["incoming-armies"]).toBeNull();
  expect(await places(failed)).toEqual([176, undefined]);

  expect(readTogether(["incoming-armies"], ["incoming-armies", "goal"])).toEqual([
    "incoming-armies",
  ]);
  expect(readTogether(["goal"], after.layout)).toEqual(["goal"]);
});

/**
 * A client whose player page never answers, so any other read seen must have
 * started without waiting for it.
 */
function slowPageContext() {
  const waiting = () => new Promise<never>(() => undefined);
  const client = {
    getPlayer: reads.getPlayer.mockReset().mockImplementation(waiting),
    getTrackedLeaderboard: reads.getTrackedLeaderboard
      .mockReset()
      .mockImplementation(waiting),
    getPlayerSeasons: reads.getPlayerSeasons.mockReset().mockImplementation(waiting),
  };
  const ctx: CardContext = {
    client: client as unknown as PythonClient,
    selected: { tag: TAG, name: "Nova", state: "tracking" } as LinkedPlayerCard,
    settings: defaultSettings(),
  };
  return { client, ctx };
}

it("reads the Cutoffs card's live lines without waiting for the player page", async () => {
  const { client, ctx } = slowPageContext();
  readCards(["cutoffs"], ctx, IDENTITY);
  await vi.waitFor(() =>
    expect(client.getTrackedLeaderboard).toHaveBeenCalledTimes(
      ctx.settings.cutoffs.length,
    ),
  );
  ctx.settings.cutoffs.forEach((top, index) =>
    expect(client.getTrackedLeaderboard).toHaveBeenNthCalledWith(
      index + 1,
      1,
      "live",
      top - 1,
      undefined,
    ),
  );
  expect(client.getPlayer).toHaveBeenCalledWith(TAG, true, true);
});

it("reads the Rivals card's live board without waiting for the player page", async () => {
  const { client, ctx } = slowPageContext();
  readCards(["rivals-watch"], ctx, IDENTITY);
  await vi.waitFor(() =>
    expect(client.getTrackedLeaderboard).toHaveBeenCalledWith(
      7,
      "live",
      0,
      undefined,
      TAG,
    ),
  );
});

it("reads the Season graph's Season list without waiting for the player page", async () => {
  const { client, ctx } = slowPageContext();
  readCards(["season-graph"], ctx, IDENTITY);
  await vi.waitFor(() => expect(client.getPlayerSeasons).toHaveBeenCalledWith(TAG));
});

it("drops a failed Season list read when the player page is missing", async () => {
  const { client, ctx } = slowPageContext();
  client.getPlayer.mockResolvedValue(null as never);
  client.getPlayerSeasons.mockRejectedValue(new Error("down") as never);
  const cards = readCards(["season-graph"], ctx, IDENTITY);
  await expect(cards["season-graph"]).resolves.toBeNull();
});

it("reads other players' pages for Rivals and Watchlist once each, without their battles", async () => {
  const entry = (rank: number) => ({
    tag: rank === 4 ? TAG : `#P${rank}`,
    name: `P${rank}`,
    rank,
    trophies: 5400 - rank,
    freshness: { observedAt: "2026-11-07T12:00:00Z" },
  });
  const board = { totalEntries: 7, entries: [1, 2, 3, 4, 5, 6, 7].map(entry) };
  const client = {
    getPlayer: reads.getPlayer.mockReset().mockImplementation(async () => null),
    getTrackedLeaderboard: reads.getTrackedLeaderboard
      .mockReset()
      .mockImplementation(async () => board),
    listGroups: vi.fn(async () => ({
      calendar: CALENDAR,
      groups: [{ groupId: "mates", name: "Mates", tags: ["#P1", "#Q9"], players: [] }],
      season: "1793595600",
    })),
  };
  const ctx: CardContext = {
    client: client as unknown as PythonClient,
    selected: { tag: TAG, name: "Nova", state: "tracking" } as LinkedPlayerCard,
    settings: { ...defaultSettings(), groupWindow: "season" },
  };
  const cards = readCards(["rivals-watch", "group-watch"], ctx, IDENTITY);
  await Promise.all(Object.values(cards));
  const calls = client.getPlayer.mock.calls.map((call) => call.join(" "));
  expect(calls.sort()).toEqual([
    "#LQ2V8PJ0 true true",
    "#P1 false true",
    "#P2 false true",
    "#P3 false true",
    "#P5 false true",
    "#P6 false true",
    "#P7 false true",
    "#Q9 false true",
  ]);
});

it("keeps the supplied Live calendar on Cutoffs when the player page is missing", async () => {
  const { client, ctx } = slowPageContext();
  ctx.settings.cutoffs = [1];
  client.getPlayer.mockResolvedValue(null as never);
  client.getTrackedLeaderboard.mockResolvedValue({
    calendar: CALENDAR,
    entries: [{ rank: 1, trophies: 5400, freshness: { observedAt: CALENDAR.as_of } }],
  } as never);
  const cards = readCards(["cutoffs"], ctx, IDENTITY);
  expect((await cards.cutoffs)?.calendar).toEqual(CALENDAR);
});
