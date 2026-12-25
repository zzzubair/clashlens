import { createElement } from "react";
import { createStaticHandler, useLoaderData } from "react-router";
import { describe, expect, it } from "vitest";

import type { FrontPageData } from "../../app/components/FrontPage";
import { HomeA } from "../../app/components/HomeA";
import type { TrackedLeaderboard, TrackedPlayerEntry } from "../../app/lib/contracts";
import { isNewLookEnabled } from "../../app/server/config.server";
import { renderStaticRoute } from "../fixtures/static-route";

const LIVE_TOP_TEN: [trophies: number, resetRank: number][] = [
  [6012, 4],
  [6005, 9],
  [5998, 1],
  [5983, 6],
  [5961, 2],
  [5940, 13],
  [5917, 10],
  [5890, 3],
  [5872, 18],
  [5851, 14],
];
const TAGS = [
  "#2PY0",
  "#2PY2",
  "#2PY8",
  "#2PY9",
  "#2PYP",
  "#2PYY",
  "#2PYL",
  "#2PYQ",
  "#2PYG",
  "#2PYR",
];

function liveBoard(): TrackedLeaderboard {
  const entries = LIVE_TOP_TEN.map(
    ([trophies, resetRank], index): TrackedPlayerEntry => ({
      rank: index + 1,
      tag: TAGS[index],
      name: `Player ${index + 1}`,
      clan: index === 1 || index === 6 ? "Unknown" : "Sky Harbor",
      trophies,
      freshness: { state: "fresh", observedAt: "2030-12-22T20:55:00Z", ageSeconds: 1200 },
      state: "available",
      confidence: "high",
      resetRank,
      todayChange: null,
      recentDays: [],
    }),
  );
  return {
    kind: "tracked-leaderboard",
    calendar: null,
    view: "live",
    entries,
    totalTracked: 12480,
    totalEntries: 12480,
    page: 1,
    pageSize: 10,
    pageCount: 1248,
    generatedAt: "2030-12-22T21:15:00Z",
    hasPrevious: false,
    hasNext: true,
    daily: null,
    coverage: {
      state: "complete",
      trackedPlayers: 12480,
      measuredPercent: 100,
      note: "",
    },
    provenance: {
      source: "current accepted profiles",
      observedAt: "2030-12-22T20:55:00Z",
      freshness: "fresh",
      confidence: "high",
      coverage: "complete",
      version: "tracked-trophies-attack-destruction-v2",
    },
    sourceObservations: {
      newestObservedAt: "2030-12-22T20:55:00Z",
      oldestObservedAt: "2030-12-22T20:40:00Z",
      staleCount: 0,
    },
    qualityStates: [],
  };
}

async function renderHome(data: Partial<FrontPageData>) {
  const front: FrontPageData = {
    loginAvailable: true,
    dashboardEnabled: false,
    leaderboard: null,
    error: null,
    ...data,
  };
  function Home() {
    return createElement(HomeA, { data: useLoaderData<FrontPageData>() });
  }
  const handler = createStaticHandler([
    { path: "/", Component: Home, loader: () => front },
  ]);
  const context = await handler.query(new Request("https://clashlens.example/"));
  return renderStaticRoute(handler, context);
}

describe("the switch that keeps the new look away from Clashers until the Season ends", () => {
  it("is on only when CLASHLENS_NEW_LOOK says exactly true", () => {
    expect(isNewLookEnabled({})).toBe(false);
    expect(isNewLookEnabled({ CLASHLENS_NEW_LOOK: "1" })).toBe(false);
    expect(isNewLookEnabled({ CLASHLENS_NEW_LOOK: "false" })).toBe(false);
    expect(isNewLookEnabled({ CLASHLENS_NEW_LOOK: "true" })).toBe(true);
  });
});

describe("Home in the new look", () => {
  it("shows the Live top 10 with one # per rank, moves since Reset and gaps to first", async () => {
    const html = await renderHome({ leaderboard: liveBoard() });
    const plates = [...html.matchAll(/<span class="ha-plate">([^<]*)<\/span>/g)].map(
      (match) => match[1],
    );
    expect(plates).toEqual(["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"]);
    expect(html).not.toContain("##");
    expect(html).toContain('href="/players/%232PY0"');
    expect(html).toContain(
      'aria-label="Player 1, Sky Harbor, rank 1, up 3 since Reset, 6,012 trophies"',
    );
    expect(html).toContain(
      'aria-label="Player 3, Sky Harbor, rank 3, down 2 since Reset, 5,998 trophies, 14 behind first"',
    );
    expect(html).toContain('<span class="ha-gap">−161</span>');
    expect(html).toContain("All 12,480 ranked players");
  });

  it("says No clan for a player without one, as Rankings does", async () => {
    const html = await renderHome({ leaderboard: liveBoard() });
    expect(html.match(/>No clan</g)).toHaveLength(2);
    expect(html).not.toContain(">Unknown<");
    expect(html).toContain(
      'aria-label="Player 2, rank 2, up 7 since Reset, 6,005 trophies, 7 behind first"',
    );
  });

  it("gives the sample dashboard 8 slots for attacks and 8 for defenses, as a Legend day has", async () => {
    const html = await renderHome({ dashboardEnabled: true });
    const rows = [...html.matchAll(/<div class="ha-hits"[^>]*>(.*?)<\/div>/g)].map(
      (match) => match[1].match(/<span/g)?.length,
    );
    expect(rows).toEqual([8, 8]);
    expect(html).toContain("Create a free account");
  });

  it("does not call a top ten fresh when some of its rows are more than 10 minutes old, from the review", async () => {
    const mixed = liveBoard();
    for (const entry of mixed.entries.slice(0, 3))
      entry.freshness.observedAt = "2030-12-22T21:10:00Z";
    mixed.sourceObservations!.newestObservedAt = "2030-12-22T21:10:00Z";
    const mixedHtml = await renderHome({ leaderboard: mixed });
    expect(mixedHtml).toContain("7 of 10 more than 10 minutes old");
    expect(mixedHtml).not.toContain("Updated");

    const allOld = liveBoard();
    allOld.sourceObservations!.newestObservedAt = "2030-12-22T21:14:00Z";
    const allOldHtml = await renderHome({ leaderboard: allOld });
    expect(allOldHtml).toMatch(
      /Updated <time dateTime="2030-12-22T20:55:00Z"[^>]*>20 min ago/,
    );
  });
});
