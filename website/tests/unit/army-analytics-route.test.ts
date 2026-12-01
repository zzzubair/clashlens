import { CALENDAR, SEASON_BOUNDS } from "../fixtures/player-route-data";
vi.mock("../../app/services/army-analytics.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/army-analytics.server")>();
  return {
    ...actual,
    getArmyAnalytics: async (...args: Parameters<typeof actual.getArmyAnalytics>) =>
      mocks.createPythonClient().getArmyAnalytics(...args),
    getArmySeasonSummary: async (
      ...args: Parameters<typeof actual.getArmySeasonSummary>
    ) => mocks.createPythonClient().getArmySeasonSummary(...args),
    getArmySeasons: async (...args: Parameters<typeof actual.getArmySeasons>) =>
      mocks.createPythonClient().getArmySeasons(...args),
  };
});
import { createServer, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  createPythonClient: vi.fn(),
  openPage: null as { states: unknown[]; next: number } | null,
}));

// A page left open keeps its state from one in-page visit to the next, as
// React does in the browser; server renders otherwise start fresh.
vi.mock("react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react")>();
  return {
    ...actual,
    useState: (initialState: unknown) => {
      const [value, setValue] = actual.useState(initialState);
      const page = mocks.openPage;
      if (!page) return [value, setValue];
      const index = page.next++;
      if (index === page.states.length) page.states.push(value);
      return [
        page.states[index],
        (next: unknown) => {
          page.states[index] = next;
          setValue(next);
        },
      ];
    },
  };
});

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return { ...actual, createPythonClient: mocks.createPythonClient };
});

import { loader as armyLoader } from "../../app/pages/data/armies.server";
import ArmyRoute from "../../app/pages/armies";
import { PythonApiError } from "../../app/services/python-response.server";

const SEASON = "1785714000";
const SEASON_END = (Number(SEASON) + 28 * 86400) * 1000;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: SEASON_END - 10 * 86_400_000 });
});

afterEach(() => {
  vi.useRealTimers();
});

function requestFor(query: string) {
  return new Request(`https://clashlens.example/analytics/armies?${query}`);
}

async function renderArmyRoute(query: string) {
  const handler = createStaticHandler([
    { path: "/analytics/armies", Component: ArmyRoute, loader: armyLoader },
  ]);
  const context = await handler.query(requestFor(query));
  if (context instanceof Response) throw new Error("unexpected response");
  return renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
    }),
  );
}

function renderedText(html: string) {
  return html
    .replaceAll("<!-- -->", "")
    .replace(/<[^>]*>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function currentAnalytics(
  population: string,
  coveredDays: number[],
  cohortPlayers: number,
  staleOrUncertainCohortMembers = 0,
  streakGapDays: number[] = [],
) {
  return {
    kind: "army-analytics",
    calendar: CALENDAR,
    seasonBounds: SEASON_BOUNDS[SEASON],
    selection: {
      lens: "offense",
      season: SEASON,
      startDay: coveredDays[0],
      endDay: coveredDays[coveredDays.length - 1],
      population,
      category: "troops",
      sort: "usage-rate",
    },
    totalAttacks: 0,
    usableArmySample: 0,
    armyStates: {},
    armyStatesSumConfirmed: true,
    unknownAffectedAttacks: 0,
    unknownComponentOccurrences: 0,
    perspectiveDisagreementCount: 0,
    missingTrophyMembershipEvidence: 0,
    cohortEvidence: {
      cohortPlayers,
      staleOrUncertainCohortMembers,
      streakExcludedPlayers: 0,
      shieldedPlayerDays: 0,
    },
    collectionCoverage: {
      state: "complete",
      completedDays: coveredDays.length,
      coveredDays,
      streakGapDays,
    },
    freshness: { state: "frozen" },
    reproducibility: {
      officialSeasonId: SEASON,
      legendDays: [coveredDays[0], coveredDays[coveredDays.length - 1]],
      snapshotVersions: [],
    },
    versions: { decoder: "decoder", catalog: "catalog", analytics: "v3" },
    publicationIdentity: "publication",
    rows: [],
  };
}

describe("army analytics route historical reads", () => {
  beforeEach(() => {
    mocks.createPythonClient.mockReset();
  });

  it("keeps unresolved legacy Seasons selectable beside dated Seasons, named from their id as before", async () => {
    mocks.createPythonClient.mockReturnValue({
      getArmySeasonSummary: vi
        .fn()
        .mockResolvedValue(currentAnalytics("all", [1, 28], 0)),
      getArmySeasons: vi
        .fn()
        .mockResolvedValue([
          SEASON_BOUNDS[SEASON],
          { id: "1783296000", start: null, end: null },
          { id: "legacy-unresolved", start: null, end: null },
        ]),
    });
    const html = await renderArmyRoute(`season=${SEASON}&category=troops`);
    expect(html).toContain('<option value="1783296000">6 Jul – 2 Aug 2026</option>');
    expect(html).toContain('<option value="legacy-unresolved">Past Season</option>');
    expect(html).toContain(`<option value="${SEASON}" selected="">`);
  });

  it("serves a historical season's attacks from the whole-season summary without day or population filters", async () => {
    const getArmySeasonSummary = vi.fn().mockResolvedValue({ selection: {} });
    const getArmyAnalytics = vi.fn();
    mocks.createPythonClient.mockReturnValue({
      getArmySeasonSummary,
      getArmyAnalytics,
    });
    const data = await armyLoader({
      request: requestFor(
        `season=${SEASON}&lens=defense&start_day=3&end_day=9&population=top-100&category=troops&sort=usage-rate`,
      ),
      params: {},
    } as never);
    // Day ranges and population selections in the URL are not forwarded:
    // the historical form disables those controls.
    expect(getArmyAnalytics).not.toHaveBeenCalled();
    expect(getArmySeasonSummary).toHaveBeenCalledTimes(1);
    const [season, query] = getArmySeasonSummary.mock.calls[0] as [
      string,
      URLSearchParams,
    ];
    expect(season).toBe(SEASON);
    expect(query.has("lens")).toBe(false);
    expect(query.get("category")).toBe("troops");
    expect(query.get("sort")).toBe("usage-rate");
    expect(query.has("start_day")).toBe(false);
    expect(query.has("end_day")).toBe(false);
    expect(query.has("population")).toBe(false);
    expect(data).toMatchObject({
      error: null,
      seasonEmpty: null,
      historicalSummary: true,
    });
  });

  it("says army types are being prepared while the saved armies are sorted", async () => {
    mocks.createPythonClient.mockReturnValue({
      getArmyAnalytics: vi
        .fn()
        .mockRejectedValue(new PythonApiError(404, { error: "army_types_preparing" })),
    });
    const html = await renderArmyRoute("");
    const text = renderedText(html);
    expect(text).toContain("Army types are being prepared");
    expect(text).toContain("Back in a few minutes; Unit usage works now.");
    expect(text).not.toContain("No army stats for this season yet");
    expect(html).toContain('href="/analytics/armies?category=troops"');
  });

  it("reports unavailable when historical detail exists but its summary is missing", async () => {
    const getArmySeasonSummary = vi
      .fn()
      .mockRejectedValue(
        new PythonApiError(404, { error: "army_analytics_unavailable" }),
      );
    const getArmyAnalytics = vi.fn().mockResolvedValue({ selection: {} });
    mocks.createPythonClient.mockReturnValue({
      getArmySeasonSummary,
      getArmyAnalytics,
    });
    const data = await armyLoader({
      request: requestFor(
        `season=${SEASON}&lens=defense&start_day=3&end_day=9&population=band-51-100&category=heroes&sort=usage-count`,
      ),
      params: {},
    } as never);
    expect(getArmySeasonSummary).toHaveBeenCalledTimes(1);
    expect(getArmyAnalytics).not.toHaveBeenCalled();
    expect(data).toMatchObject({
      init: { status: 404 },
      data: {
        analytics: null,
        historicalSummary: true,
        error: { error: { code: "unavailable" } },
      },
    });
  });

  it("does not fall back on validation or other errors", async () => {
    for (const summaryError of [
      new PythonApiError(422, { error: "invalid_army_analytics_selection" }),
      new PythonApiError(404, { error: "missing" }),
      new Error("boom"),
    ]) {
      const getArmySeasonSummary = vi.fn().mockRejectedValue(summaryError);
      const getArmyAnalytics = vi.fn();
      mocks.createPythonClient.mockReturnValue({
        getArmySeasonSummary,
        getArmyAnalytics,
      });
      await armyLoader({
        request: requestFor(`season=${SEASON}&lens=defense`),
        params: {},
      } as never);
      expect(getArmyAnalytics).not.toHaveBeenCalled();
    }
  });

  it("asks for the current season's attacks over every finished day, keeping a top group", async () => {
    const getArmySeasonSummary = vi.fn();
    const getArmyAnalytics = vi.fn().mockResolvedValue({ selection: {} });
    mocks.createPythonClient.mockReturnValue({
      getArmySeasonSummary,
      getArmyAnalytics,
    });
    const data = await armyLoader({
      request: requestFor(
        "season=current&lens=defense&start_day=3&end_day=9&population=top-300&category=troops&sort=usage-rate",
      ),
      params: {},
    } as never);
    expect(getArmySeasonSummary).not.toHaveBeenCalled();
    expect(getArmyAnalytics).toHaveBeenCalledTimes(1);
    const [query] = getArmyAnalytics.mock.calls[0] as [URLSearchParams];
    // Old links may still carry a lens or day range; the API's defaults
    // (attacks, Day 1 to the latest finished day) apply instead.
    expect(query.has("lens")).toBe(false);
    expect(query.has("start_day")).toBe(false);
    expect(query.has("end_day")).toBe(false);
    expect(query.get("population")).toBe("top-300");
    expect(data).toMatchObject({ error: null, seasonEmpty: null });

    // Only leaderboard tops are offered; a visit without one, or an old link
    // to any other group, shows the Top 1,000.
    for (const old of [
      "",
      "band-51-100",
      "streak-top-100",
      "trophies-3800-4999",
      "top-3000",
    ]) {
      await armyLoader({
        request: requestFor(`season=current&category=troops&population=${old}`),
        params: {},
      } as never);
      const [oldQuery] = getArmyAnalytics.mock.lastCall as [URLSearchParams];
      expect(oldQuery.get("population")).toBe("top-1000");
    }

    // Switching between Armies and Unit usage starts again from Top 1,000.
    getArmyAnalytics.mockResolvedValue(currentAnalytics("top-50", [1], 0));
    const html = await renderArmyRoute(
      "season=current&category=troops&population=top-50",
    );
    expect(html).toContain(
      'href="/analytics/armies?season=current&amp;category=army-types"',
    );
  });

  it("opens a visit with no query on armies, not the captured unit preview", async () => {
    const getArmyAnalytics = vi
      .fn()
      .mockResolvedValue(currentAnalytics("top-100", [1], 0));
    mocks.createPythonClient.mockReturnValue({ getArmyAnalytics });
    const result = await armyLoader({ request: requestFor(""), params: {} } as never);
    const [query] = getArmyAnalytics.mock.calls[0] as [URLSearchParams];
    expect(query.get("category")).toBe("army-types");
    expect(result).toMatchObject({ requestedSeason: "current", error: null });

    const units = await armyLoader({
      request: requestFor("category=troops"),
      params: {},
    } as never);
    expect(getArmyAnalytics).toHaveBeenCalledTimes(1);
    expect(units).toMatchObject({
      analytics: { selection: { category: "troops" } },
      error: null,
    });
  });

  it("names the finished days covered when current-season days are missing", async () => {
    const untracked = Array.from({ length: 22 }, (_, index) => index + 1).concat(24);
    mocks.createPythonClient.mockReturnValue({
      getArmyAnalytics: vi
        .fn()
        .mockResolvedValueOnce(
          currentAnalytics("top-100", [23, 25, 26], 100, 0, untracked),
        )
        .mockResolvedValueOnce(currentAnalytics("top-100", [1, 2, 3], 100)),
    });
    const html = await renderArmyRoute("season=current");
    expect(renderedText(html)).toContain("Days 23, 25–26 of 28");
    expect(renderedText(html)).toContain("Days not tracked: 1–22, 24.");
    expect(html).not.toContain('name="start_day"');
    expect(html).not.toContain('name="end_day"');
    const complete = await renderArmyRoute("season=current");
    expect(renderedText(complete)).toContain("Days 1–3 of 28");
    expect(renderedText(complete)).not.toContain("not tracked");
  });

  it("offers Clan Castle Troops as a unit type, keeping old checkbox links", async () => {
    const getArmyAnalytics = vi.fn().mockResolvedValue({ selection: {} });
    mocks.createPythonClient.mockReturnValue({ getArmyAnalytics });

    await armyLoader({
      request: requestFor("season=current&category=troops&cc=1"),
      params: {},
    } as never);
    expect(getArmyAnalytics.mock.calls[0][0].get("category")).toBe("cc-troops");

    await armyLoader({
      request: requestFor("season=current&category=troops"),
      params: {},
    } as never);
    expect(getArmyAnalytics.mock.calls[1][0].get("category")).toBe("troops");

    getArmyAnalytics.mockResolvedValue(currentAnalytics("top-100", [1], 0));
    const html = await renderArmyRoute("season=current&category=troops");
    expect(html).toMatch(/href="[^"]*category=cc-troops"[^>]*>Clan Castle Troops</);
    expect(html).not.toContain('type="checkbox"');
  });

  it("does not show regular troop results for an unavailable past-season Clan Castle selection", async () => {
    const getArmySeasonSummary = vi
      .fn()
      .mockRejectedValue(
        new PythonApiError(404, { error: "army_analytics_unavailable" }),
      );
    const getArmyAnalytics = vi.fn();
    mocks.createPythonClient.mockReturnValue({
      getArmySeasonSummary,
      getArmyAnalytics,
    });

    const result = await armyLoader({
      request: requestFor(`season=${SEASON}&category=troops&cc=1`),
      params: {},
    } as never);
    expect(getArmySeasonSummary.mock.calls[0][1].get("category")).toBe("cc-troops");
    expect(getArmyAnalytics).not.toHaveBeenCalled();
    expect(result).toMatchObject({
      init: { status: 404 },
      data: { analytics: null, error: { error: { code: "unavailable" } } },
    });
  });

  it("uses captured-preview defaults only when filters are absent", async () => {
    const defaults = await armyLoader({
      request: requestFor("recent=1"),
      params: {},
    } as never);
    expect(defaults).toMatchObject({
      analytics: {
        selection: {
          lens: "offense",
          population: "top-100",
          category: "troops",
          sort: "usage-rate",
        },
      },
      error: null,
    });

    const selected = await armyLoader({
      request: requestFor(
        "recent=1&lens=defense&population=top-50&category=spells&sort=usage-count",
      ),
      params: {},
    } as never);
    expect(selected).toMatchObject({
      analytics: {
        selection: {
          lens: "offense",
          population: "top-50",
          category: "spells",
          sort: "usage-count",
        },
      },
      error: null,
    });

    const clanCastle = await armyLoader({
      request: requestFor("recent=1&cc=1"),
      params: {},
    } as never);
    expect(clanCastle).toMatchObject({
      analytics: { selection: { category: "cc-troops" } },
      error: null,
    });
  });

  it.each([
    "population=top-99",
    "category=unknown",
    "sort=alphabetical",
    "sample=0",
    "sample=no",
    "sample=",
  ])("rejects an invalid captured-preview filter: %s", async (filter) => {
    const result = await armyLoader({
      request: requestFor(`recent=1&${filter}`),
      params: {},
    } as never);
    expect(result).toMatchObject({
      init: { status: 422 },
      data: {
        analytics: null,
        error: { error: { code: "invalid_input" } },
      },
    });
  });

  it("redirects the original sample link to the captured preview", async () => {
    const result = await armyLoader({
      request: requestFor(
        "sample=1&season=current&start_day=1&end_day=7&category=spells",
      ),
      params: {},
    } as never);
    expect(result).toBeInstanceOf(Response);
    expect((result as Response).status).toBe(302);
    expect((result as Response).headers.get("location")).toBe(
      "?category=spells&recent=1",
    );
  });
});

describe("army analytics current season end", () => {
  beforeEach(() => {
    mocks.createPythonClient.mockReset();
  });

  it("shows a current-season result before its 28 days end", async () => {
    vi.setSystemTime(SEASON_END - 1);
    mocks.createPythonClient.mockReturnValue({
      getArmyAnalytics: vi.fn().mockResolvedValue(currentAnalytics("top-100", [27], 100)),
    });
    const html = await renderArmyRoute("season=current");
    expect(html).toContain('aria-label="Army statistics"');
    expect(renderedText(html)).not.toContain("A new season is underway");
  });
});

describe("army analytics player groups", () => {
  beforeEach(() => {
    mocks.createPythonClient.mockReset();
  });

  it.each(["top-300", "top-2000", "top-10000"])(
    "asks the API for %s",
    async (population) => {
      const getArmyAnalytics = vi.fn().mockResolvedValue({ selection: {} });
      mocks.createPythonClient.mockReturnValue({ getArmyAnalytics });
      await armyLoader({
        request: requestFor(`season=current&population=${population}`),
        params: {},
      } as never);
      const [query] = getArmyAnalytics.mock.calls[0] as [URLSearchParams];
      expect(query.get("population")).toBe(population);
    },
  );

  it("keeps the picker and explains a request that hits the 5-second limit", async () => {
    const actual = await vi.importActual<
      typeof import("../../app/services/army-analytics.server")
    >("../../app/services/army-analytics.server");
    let reply: (response: ServerResponse) => void = () => {};
    const server = createServer((_request, response) => reply(response));
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const saved = {
      url: process.env.CLASHLENS_PYTHON_API_URL,
      secret: process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64,
    };
    process.env.CLASHLENS_PYTHON_API_URL = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`;
    process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64 =
      "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8";
    mocks.createPythonClient.mockReturnValue(actual);
    const timeout = AbortSignal.timeout.bind(AbortSignal);
    const limit = vi.spyOn(AbortSignal, "timeout").mockImplementation(() => timeout(100));
    const tooLong =
      "This player group took too long to load right now. Try a smaller group.";
    const json = { "content-type": "application/json" };
    try {
      for (const [when, send, message] of [
        ["waiting for the reply", () => {}, tooLong],
        [
          "reading the reply",
          (response: ServerResponse) => {
            response.writeHead(200, json);
            response.write('{"kind":');
          },
          tooLong,
        ],
        [
          "the database cancels",
          (response: ServerResponse) =>
            response.writeHead(503, json).end('{"error":"timeout"}'),
          tooLong,
        ],
        [
          "the service fails another way",
          (response: ServerResponse) =>
            response.writeHead(503, json).end('{"error":"service_unavailable"}'),
          "the live service is unavailable",
        ],
      ] as const) {
        reply = send;
        const html = await renderArmyRoute("season=current&population=top-10000");
        const text = renderedText(html);
        expect(text, when).toContain(message);
        expect(text, when).not.toContain("malformed");
        expect(html).not.toContain("<table");
        expect(html).toMatch(/<option value="top-10000" selected="">/);
      }
      expect(limit).toHaveBeenCalledWith(5_000);
    } finally {
      limit.mockRestore();
      server.closeAllConnections();
      server.close();
      for (const [name, value] of [
        ["CLASHLENS_PYTHON_API_URL", saved.url],
        ["CLASHLENS_PYTHON_HMAC_SECRET_B64", saved.secret],
      ] as const) {
        if (value === undefined) delete process.env[name];
        else process.env[name] = value;
      }
    }
  });
});

describe("army analytics loader reads", () => {
  beforeEach(() => {
    mocks.createPythonClient.mockReset();
  });

  const load = (query: string) =>
    armyLoader({ request: requestFor(query), params: {} } as never);

  it("asks for a chosen sort, or Usage by default, this Season and a past one", async () => {
    const getArmyAnalytics = vi
      .fn()
      .mockResolvedValue(currentAnalytics("top-100", [1], 0));
    const getArmySeasonSummary = vi
      .fn()
      .mockResolvedValue(currentAnalytics("all", [1], 0));
    mocks.createPythonClient.mockReturnValue({
      getArmyAnalytics,
      getArmySeasonSummary,
      getArmySeasons: vi.fn().mockResolvedValue([]),
    });
    await load("season=current&sort=average-trophies&lens=defense");
    const [current] = getArmyAnalytics.mock.lastCall as [URLSearchParams];
    expect(current.get("category")).toBe("army-types");
    expect(current.get("sort")).toBe("average-trophies");
    expect(current.has("lens")).toBe(false);

    await load("season=current&category=troops");
    const [units] = getArmyAnalytics.mock.lastCall as [URLSearchParams];
    expect(units.get("category")).toBe("troops");
    expect(units.get("sort")).toBe("usage-rate");

    await load(`season=${SEASON}&category=troops`);
    const [pastSeason, pastUnits] = getArmySeasonSummary.mock.lastCall as [
      string,
      URLSearchParams,
    ];
    expect(pastSeason).toBe(SEASON);
    expect(pastUnits.get("category")).toBe("troops");
    expect(pastUnits.get("sort")).toBe("usage-rate");
    // Only a past Season's Armies keep a Top N.
    expect(pastUnits.has("population")).toBe(false);
  });

  it("says Armies are not available for a past Season with none saved, staying on Armies", async () => {
    const getArmySeasonSummary = vi
      .fn()
      .mockRejectedValue(
        new PythonApiError(404, { error: "army_analytics_unavailable" }),
      );
    mocks.createPythonClient.mockReturnValue({
      getArmySeasonSummary,
      getArmySeasons: vi.fn().mockResolvedValue([SEASON_BOUNDS[SEASON]]),
    });
    const result = await load(`season=${SEASON}&category=army-types`);
    const [, query] = getArmySeasonSummary.mock.calls[0] as [string, URLSearchParams];
    expect(query.get("category")).toBe("army-types");
    expect(query.get("population")).toBe("top-1000");
    expect(result).toMatchObject({
      init: { status: 404 },
      data: {
        analytics: null,
        armiesNotAvailable: true,
        historicalSummary: true,
        requestedSeason: SEASON,
        pastSeasons: [SEASON_BOUNDS[SEASON]],
        error: {
          error: { code: "unavailable", message: "No army types saved for this season." },
        },
      },
    });
  });

  it("reads a past Season's Armies for the chosen Top N", async () => {
    const analytics = currentAnalytics("top-200", [1, 2, 5], 0);
    const getArmySeasonSummary = vi.fn().mockResolvedValue(analytics);
    mocks.createPythonClient.mockReturnValue({
      getArmySeasonSummary,
      getArmySeasons: vi.fn().mockResolvedValue([SEASON_BOUNDS[SEASON]]),
    });
    const result = await load(`season=${SEASON}&population=top-200`);
    const [season, query] = getArmySeasonSummary.mock.calls[0] as [
      string,
      URLSearchParams,
    ];
    expect(season).toBe(SEASON);
    expect(query.get("category")).toBe("army-types");
    expect(query.get("population")).toBe("top-200");
    expect(result).toMatchObject({
      analytics,
      error: null,
      historicalSummary: true,
      requestedSeason: SEASON,
      pastSeasons: [SEASON_BOUNDS[SEASON]],
    });
  });

  it("lists only seasons that have army data, and none when that list fails", async () => {
    const analytics = currentAnalytics("top-100", [1], 0);
    const getArmySeasons = vi.fn().mockResolvedValue([]);
    mocks.createPythonClient.mockReturnValue({
      getArmyAnalytics: vi.fn().mockResolvedValue(analytics),
      getArmySeasons,
    });
    expect(await load("season=current")).toMatchObject({ analytics, pastSeasons: [] });
    getArmySeasons.mockResolvedValue([SEASON_BOUNDS[SEASON]]);
    expect(await load("season=current")).toMatchObject({
      analytics,
      pastSeasons: [SEASON_BOUNDS[SEASON]],
    });
    getArmySeasons.mockRejectedValue(new Error("boom"));
    expect(await load("season=current")).toMatchObject({ analytics, pastSeasons: [] });
  });
});
