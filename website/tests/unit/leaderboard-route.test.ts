import { CALENDAR } from "../fixtures/player-route-data";
vi.mock("../../app/services/leaderboard.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/leaderboard.server")>();
  return {
    ...actual,
    getTrackedLeaderboard: async (
      ...args: Parameters<typeof actual.getTrackedLeaderboard>
    ) => (() => mocks)().getTrackedLeaderboard(...args),
  };
});
vi.mock("../../app/services/leaderboard-search.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/leaderboard-search.server")>();
  return {
    ...actual,
    searchLeaderboard: async (...args: Parameters<typeof actual.searchLeaderboard>) =>
      (() => mocks)().searchLeaderboard(...args),
  };
});
vi.mock("../../app/services/public-user.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/public-user.server")>();
  return {
    ...actual,
    getPublicUser: async (...args: Parameters<typeof actual.getPublicUser>) =>
      (() => mocks)().getPublicUser(...args),
  };
});
import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { beforeEach, expect, it, vi } from "vitest";
import type { TrackedLeaderboard } from "../../app/lib/contracts";

const mocks = vi.hoisted(() => ({
  getTrackedLeaderboard: vi.fn(),
  searchLeaderboard: vi.fn(),
  getAccount: vi.fn(),
  getPublicUser: vi.fn(),
  readLoginIdentity: vi.fn(),
}));
vi.mock("../../app/services/python.server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../app/services/python.server")>()),
  createPythonClient: () => mocks,
}));
// Signed out unless a test signs in.
vi.mock("../../app/server/config.server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../app/server/config.server")>()),
  getWebsiteConfig: () => ({}),
}));
vi.mock("../../app/server/actions.server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../app/server/actions.server")>()),
  readLoginIdentity: mocks.readLoginIdentity,
}));

import { loader } from "../../app/pages/data/rankings.server";
import Leaderboard from "../../app/pages/rankings";
import { PythonApiError } from "../../app/services/python-response.server";

const board: TrackedLeaderboard = {
  kind: "tracked-leaderboard",
  calendar: CALENDAR,
  view: "live",
  entries: [
    {
      rank: 101,
      tag: "#2PP",
      name: "Nova",
      clan: "Northwind",
      trophies: 7211,
      freshness: {
        state: "stale",
        observedAt: "2026-10-02T11:40:00Z",
        ageSeconds: 1200,
      },
      state: "stale",
      confidence: "high",
      resetRank: null,
      todayChange: null,
      recentDays: [],
    },
  ],
  totalTracked: 150,
  totalEntries: 101,
  // 50 ranks a page, so rank 101 opens page 3.
  page: 3,
  pageSize: 50,
  pageCount: 3,
  generatedAt: "2026-10-02T12:00:00Z",
  hasPrevious: true,
  hasNext: false,
  daily: null,
  coverage: { state: "partial", trackedPlayers: 150, measuredPercent: 67, note: "" },
  provenance: {
    source: "current accepted profiles",
    observedAt: "2026-10-02T11:59:00Z",
    freshness: "stale",
    confidence: "partial",
    coverage: "partial",
    version: "tracked-trophies-attack-destruction-v2",
  },
  sourceObservations: {
    newestObservedAt: "2026-10-02T11:59:00Z",
    oldestObservedAt: "2026-10-02T11:30:00Z",
    staleCount: 2,
  },
  qualityStates: ["stale"],
};

async function render(query = "view=live&page=3") {
  const handler = createStaticHandler([
    { path: "/leaderboards/tracked", Component: Leaderboard, loader },
  ]);
  const context = await handler.query(
    new Request(`https://clashlens.example/leaderboards/tracked?${query}`),
  );
  if (context instanceof Response) throw new Error("unexpected redirect");
  const html = renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
      hydrate: false,
    }),
  ).replaceAll("<!-- -->", "");
  return { html, status: context.statusCode };
}

beforeEach(() => {
  mocks.getTrackedLeaderboard.mockReset().mockResolvedValue(structuredClone(board));
  mocks.readLoginIdentity.mockReset().mockResolvedValue(null);
  mocks.getAccount.mockReset().mockResolvedValue({ username: "nova" });
  mocks.getPublicUser.mockReset();
});

it("leaves out the Reset columns when no row has a Reset place", async () => {
  // A Daily board, or the minutes after a Reset before today is saved.
  const { html } = await render();
  expect(html).not.toContain("move-cell");
  expect(html).not.toContain("today-cell");
  expect(html).not.toContain("recent-cell");
});

it("takes a plain number in Live's search as a rank, and #130 as a tag", async () => {
  const load = (query: string) =>
    loader({
      request: new Request(`https://clashlens.example/leaderboards/tracked?${query}`),
    } as Parameters<typeof loader>[0]);
  for (const [typed, location] of [
    ["101", "/leaderboards/tracked?view=live&page=3&rank=101"],
    ["1%2C250", "/leaderboards/tracked?view=live&page=25&rank=1250"],
    ["%2042%20", "/leaderboards/tracked?view=live&page=1&rank=42"],
  ]) {
    const jump = await load(`view=live&page=1&q=${typed}`).catch(
      (cause: unknown) => cause,
    );
    expect((jump as Response).headers.get("Location")).toBe(location);
  }
  expect(mocks.searchLeaderboard).not.toHaveBeenCalled();
  // "#130" starts a player tag, and 0 is no rank: both are searched for.
  mocks.searchLeaderboard.mockResolvedValue({
    exactTag: null,
    hasMore: false,
    results: [],
  });
  for (const typed of ["%23130", "0"]) await load(`view=live&page=1&q=${typed}`);
  expect(mocks.searchLeaderboard.mock.calls).toEqual([["#130"], ["0"]]);
});

const loadBoard = (query: string) =>
  loader({
    request: new Request(`https://clashlens.example/leaderboards/tracked?${query}`),
  } as Parameters<typeof loader>[0]);

type BoardData = Exclude<Awaited<ReturnType<typeof loader>>, { init: unknown }>;

/** The loader's data and status, whether it answered plainly or through data(). */
async function boardData(query: string) {
  const result = (await loadBoard(query)) as object;
  if ("init" in result && "data" in result) {
    const wrapped = result as { data: BoardData; init: { status?: number } | null };
    return { data: wrapped.data, status: wrapped.init?.status ?? 200 };
  }
  return { data: result as BoardData, status: 200 };
}

const linked = {
  clan: null,
  reason: null,
  trophies: null,
  seasonResetPending: false,
  league: null,
  today: null,
};

it("reads the asked page of the Live board, 50 ranks a page", async () => {
  const { data } = await boardData("view=live&page=3");
  expect(data.leaderboard?.entries.map((entry) => entry.rank)).toEqual([101]);
  expect(mocks.getTrackedLeaderboard).toHaveBeenCalledWith(
    50,
    "live",
    100,
    undefined,
    undefined,
  );
});

it("opens the page holding a rank asked for, with that row picked", async () => {
  const jump = await loadBoard("view=live&rank=101").catch((cause: unknown) => cause);
  expect((jump as Response).headers.get("Location")).toBe(
    "/leaderboards/tracked?view=live&page=3&rank=101",
  );
  expect((await boardData("view=live&page=3&rank=101")).data.focusRank).toBe(101);
  for (const bad of ["rank=0", "rank=-3", "rank=abc", "rank=1e3", "rank=5&q=Nova"])
    await expect(loadBoard(`view=live&page=1&${bad}`)).rejects.toMatchObject({
      status: 422,
    });
});

it("keeps a rank asked for past the board's end, with a way to page one", async () => {
  mocks.getTrackedLeaderboard.mockRejectedValue(new PythonApiError(404, {}));
  const { data, status } = await boardData("view=live&page=200&rank=9999");
  expect(status).toBe(404);
  expect(data).toMatchObject({
    leaderboard: null,
    focusRank: 9999,
    pageUnavailableUrl: "/leaderboards/tracked?view=live&page=1",
  });
});

it.each([
  ["view=live&page=999", "/leaderboards/tracked?view=live&page=1"],
  [
    "view=daily&season=1785714000&day=21&page=999",
    "/leaderboards/tracked?view=daily&season=1785714000&day=21&page=1",
  ],
])(
  "offers page one for an unavailable page, keeping its view: %s",
  async (query, url) => {
    mocks.getTrackedLeaderboard.mockRejectedValue(new PythonApiError(404, {}));
    const { data, status } = await boardData(query);
    expect(status).toBe(404);
    expect(data).toMatchObject({
      leaderboard: null,
      error: null,
      pageUnavailableUrl: url,
    });
  },
);

it("keeps a service failure an error, not a missing page", async () => {
  mocks.getTrackedLeaderboard.mockRejectedValue(new PythonApiError(503, {}));
  const { data, status } = await boardData("view=live&page=3");
  expect(status).toBe(200);
  expect(data.leaderboard).toBeNull();
  expect(data.error).not.toBeNull();
  expect(data.pageUnavailableUrl).toBeNull();
});

it("reads the newest Daily board once, then names its Season and day", async () => {
  const fixture = structuredClone(board);
  fixture.view = "daily";
  fixture.daily = {
    officialSeasonId: "1791176400",
    dayNumber: 7,
    resetAt: "2026-10-12T05:00:00Z",
    seasonStartAt: "2026-10-05T05:00:00Z",
    seasonEndAt: "2026-11-02T05:00:00Z",
    previousSnapshot: null,
    nextSnapshot: null,
  };
  mocks.getTrackedLeaderboard.mockResolvedValue(fixture);
  const explicit = "/leaderboards/tracked?view=daily&season=1791176400&day=7&page=2";
  const { data, status } = await boardData("view=daily&page=2");
  expect(status).toBe(200);
  expect(data.leaderboard?.daily?.resetAt).toBe("2026-10-12T05:00:00Z");
  expect(data.latestDailyUrl).toBe(explicit);
  expect(mocks.getTrackedLeaderboard).toHaveBeenCalledTimes(1);
  expect(mocks.getTrackedLeaderboard).toHaveBeenCalledWith(
    50,
    "daily",
    50,
    undefined,
    undefined,
  );
  // An address that already names the day needs nothing more.
  const named = await boardData(explicit.split("?")[1]!);
  expect(named.data.latestDailyUrl).toBeNull();
});

it("finds a signed-in Clasher's place from the player their dashboard leads with", async () => {
  mocks.readLoginIdentity.mockResolvedValue({ provider: "google", providerSubject: "1" });
  mocks.getPublicUser.mockResolvedValue({
    username: "nova",
    displayName: "Nova",
    // The dashboard leads with the first one being tracked, so Jump to me
    // goes there too, whichever is the Discord bot's default.
    verifiedPlayers: [
      { ...linked, tag: "#8QU8J9LP", name: "Gone", state: "not_in_legend", rank: null },
      { ...linked, tag: "#2PP", name: "Nova", state: "tracking", rank: 101 },
      { ...linked, tag: "#9PJYL8RQ0", name: "Alt", state: "tracking", rank: 102 },
    ],
  });
  const { data } = await boardData("view=live&page=3");
  expect(mocks.getPublicUser).toHaveBeenCalledWith("nova");
  expect(data.me).toEqual({ tag: "#2PP", rank: 101 });
});

it("finds no place when signed out, off the board, or when the read fails", async () => {
  expect((await boardData("view=live&page=3")).data.me).toBeNull();
  expect(mocks.getAccount).not.toHaveBeenCalled();
  mocks.readLoginIdentity.mockResolvedValue({ provider: "google", providerSubject: "1" });
  mocks.getPublicUser.mockResolvedValue({
    username: "nova",
    displayName: "Nova",
    verifiedPlayers: [
      { ...linked, tag: "#9PJYL8RQ0", name: "Gone", state: "not_in_legend", rank: null },
    ],
  });
  const off = await boardData("view=live&page=3");
  expect(off.status).toBe(200);
  expect(off.data.me).toBeNull();
  // A failed read of their players never stops the board.
  mocks.getPublicUser.mockRejectedValue(new PythonApiError(503, {}));
  const failed = await boardData("view=live&page=3");
  expect(failed.data.leaderboard).not.toBeNull();
  expect(failed.data.me).toBeNull();
});
