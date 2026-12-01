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
