import { playerPage } from "../fixtures/player-route-data";
vi.mock("../../app/services/players.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/players.server")>();
  return {
    ...actual,
    getPlayer: async (...args: Parameters<typeof actual.getPlayer>) =>
      mocks.createPythonClient().getPlayer(...args),
    getPlayerSeasons: async (...args: Parameters<typeof actual.getPlayerSeasons>) =>
      mocks.createPythonClient().getPlayerSeasons(...args),
  };
});
import { PassThrough } from "node:stream";
import { createElement, type ReactElement } from "react";
import { renderToPipeableStream } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  createPythonClient: vi.fn(),
  getPlayerLookup: vi.fn(),
  getPastSeasons: vi.fn(),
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

vi.mock("../../app/services/past-seasons.server", () => ({
  getPastSeasons: mocks.getPastSeasons,
}));

import type { PastSeasonFinish } from "../../app/lib/contracts";
import { loader as playerLoader } from "../../app/pages/data/player.server";
import PlayerRoute from "../../app/pages/player";
import { PythonApiError } from "../../app/services/python-response.server";

const TAG = "#2PP";
const FINISHES: PastSeasonFinish[] = [
  {
    seasonId: "1783918800",
    seasonStart: "2026-07-13T05:00:00+00:00",
    seasonEnd: "2026-08-10T05:00:00+00:00",
    trophies: 5856,
    globalRank: 1,
  },
  {
    seasonId: "2024-07",
    seasonStart: null,
    seasonEnd: null,
    trophies: 5011,
    globalRank: 934651,
  },
  {
    seasonId: "2021-12",
    seasonStart: null,
    seasonEnd: null,
    trophies: 4965,
    globalRank: null,
  },
];

const PLAYER = playerPage({ observedAt: "2026-10-04T12:00:00Z" });

function loadPage() {
  return playerLoader({
    request: new Request("https://clashlens.example/players/%232PP"),
    params: { tag: TAG },
  } as never);
}

// Renders like a browser visit: the page first, then streamed sections.
async function renderStreamed(data: Awaited<ReturnType<typeof playerLoader>>) {
  const handler = createStaticHandler([
    { path: "/players/:tag", Component: PlayerRoute, loader: () => data },
  ]);
  const context = await handler.query(
    new Request("https://clashlens.example/players/%232PP"),
  );
  if (context instanceof Response) throw new Error("unexpected route response");
  const router = createStaticRouter(handler.dataRoutes, context);
  return renderAll(createElement(StaticRouterProvider, { router, context }));
}

function renderAll(element: ReactElement): Promise<string> {
  return new Promise((resolve, reject) => {
    const sink = new PassThrough();
    let html = "";
    sink.on("data", (chunk) => (html += chunk));
    sink.on("end", () => resolve(html));
    const { pipe } = renderToPipeableStream(element, {
      onAllReady: () => pipe(sink),
      onShellError: reject,
    });
  });
}

describe("past Seasons on the player page", () => {
  beforeEach(() => {
    mocks.createPythonClient.mockReset().mockReturnValue({
      getPlayer: vi.fn().mockResolvedValue(PLAYER),
      getPlayerSeasons: vi.fn().mockResolvedValue([]),
    });
    mocks.getPlayerLookup.mockReset().mockResolvedValue({ tag: TAG, state: "tracking" });
    mocks.getPastSeasons.mockReset();
  });

  it("does not wait for ClashKing before the rest of the page loads", async () => {
    mocks.getPastSeasons.mockReturnValue(new Promise(() => {}));
    const data = await loadPage();
    expect(data.player?.tag).toBe(TAG);
  });

  it("reads each saved finish after the page", async () => {
    mocks.getPastSeasons.mockResolvedValue(FINISHES);
    const data = await loadPage();
    expect(mocks.getPastSeasons).toHaveBeenCalledWith(TAG);
    await expect(data.pastSeasons).resolves.toEqual(FINISHES);
  });

  it("keeps the player page working when ClashKing finishes are unavailable", async () => {
    mocks.getPastSeasons.mockRejectedValue(new PythonApiError(503, { error: "timeout" }));
    const data = await loadPage();
    expect(data.player?.tag).toBe(TAG);
    expect(data.error).toBeNull();
    await expect(data.pastSeasons).resolves.toBeNull();
  });

  it("shows no section for a player without saved finishes", async () => {
    mocks.getPastSeasons.mockResolvedValue([]);
    const html = await renderStreamed(await loadPage());
    expect(html).toContain("Nova");
    expect(html).not.toContain("Older history");
  });
});

describe("past Seasons client boundary", () => {
  const saved = { ...process.env };

  beforeEach(() => {
    vi.resetModules();
    process.env.NODE_ENV = "test";
    process.env.CLASHLENS_PYTHON_API_URL = "http://python-fixture.test/";
    process.env.CLASHLENS_PYTHON_HMAC_SECRET_B64 =
      "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8";
    delete process.env.CLASHLENS_PYTHON_HMAC_SECRET_FILE;
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    process.env = { ...saved };
  });

  async function fetchWith(payload: unknown) {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify(payload), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const { getPastSeasons } = await vi.importActual<
      typeof import("../../app/services/past-seasons.server")
    >("../../app/services/past-seasons.server");
    const result = getPastSeasons(TAG);
    return { result, fetchMock };
  }

  it("reads saved finishes from the private API", async () => {
    const { result, fetchMock } = await fetchWith({
      tag: TAG,
      fetched_at: "2026-10-04T12:00:00+00:00",
      seasons: [
        {
          season_id: "1783918800",
          season_start: "2026-07-13T05:00:00+00:00",
          season_end: "2026-08-10T05:00:00+00:00",
          trophies: 5856,
          global_rank: 1,
        },
        {
          season_id: "2021-12",
          season_start: null,
          season_end: null,
          trophies: 4965,
          global_rank: null,
        },
      ],
    });
    await expect(result).resolves.toEqual([FINISHES[0], FINISHES[2]]);
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "http://python-fixture.test/v1/players/%232PP/past-seasons",
    );
  });

  it("accepts unknown official trophies without per-row source fields", async () => {
    const row = {
      season_id: "1783918800",
      season_start: "2026-07-13T05:00:00+00:00",
      season_end: "2026-08-10T05:00:00+00:00",
      trophies: null,
      global_rank: null,
    };
    const { result } = await fetchWith({ tag: TAG, seasons: [row] });
    await expect(result).resolves.toEqual([
      {
        ...FINISHES[0],
        trophies: null,
        globalRank: null,
      },
    ]);
  });

  it.each([
    { tag: "#OTHER", seasons: [] },
    {
      tag: TAG,
      seasons: [{ season_id: "2021-12", trophies: -1, global_rank: null }],
    },
    {
      tag: TAG,
      seasons: [
        {
          season_id: "1783918800",
          season_start: "2026-08-10T06:00:00+00:00",
          season_end: "2026-08-10T05:00:00+00:00",
          trophies: 5856,
          global_rank: 1,
        },
      ],
    },
  ])("refuses a malformed answer", async (payload) => {
    const { result } = await fetchWith(payload);
    await expect(result).rejects.toBeInstanceOf(Error);
  });
});
