import { playerPage } from "../fixtures/player-route-data";
vi.mock("../../app/services/leaderboard.server", () => ({
  getTrackedLeaderboard: async () => {
    throw new Error("board unavailable");
  },
}));
vi.mock("../../app/services/python-transport.server", () => ({
  requestJson: mocks.requestJson,
}));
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
import { createElement } from "react";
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
  requestJson: vi.fn(),
}));

vi.mock("../../app/services/player-lookup.server", () => ({
  getPlayerLookup: mocks.getPlayerLookup,
  startPlayerLookup: vi.fn(),
}));

vi.mock("../../app/services/past-seasons.server", () => ({
  getPastSeasons: vi.fn().mockResolvedValue([]),
}));

vi.mock("../../app/services/live-clan.server", () => ({
  getLiveClan: vi.fn().mockResolvedValue(null),
}));

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return {
    ...actual,
    createPythonClient: mocks.createPythonClient,
  };
});

import { loader as playerLoader } from "../../app/pages/data/player.server";
import PlayerRoute from "../../app/pages/player";
import "../../app/services/crews.server";
import { PythonApiError } from "../../app/services/python-response.server";

const TAG = "#2PP";

const PLAYER = playerPage({ observedAt: "2026-10-04T12:00:00Z" });

// Only the first HTML sent, which is all a browser without JavaScript shows.
async function renderPlayer(): Promise<string> {
  const data = await playerLoader({
    request: new Request("https://clashlens.example/players/%232PP"),
    params: { tag: TAG },
  } as never);
  const handler = createStaticHandler([
    { path: "/players/:tag", Component: PlayerRoute, loader: () => data },
  ]);
  const context = await handler.query(
    new Request("https://clashlens.example/players/%232PP"),
  );
  if (context instanceof Response) throw new Error("unexpected route response");
  const router = createStaticRouter(handler.dataRoutes, context);
  return new Promise((resolve, reject) => {
    const sink = new PassThrough();
    let html = "";
    sink.on("data", (chunk) => (html += chunk));
    sink.on("end", () => resolve(html.replaceAll("<!-- -->", "")));
    const { pipe, abort } = renderToPipeableStream(
      createElement(StaticRouterProvider, { router, context }),
      {
        onShellReady: () => {
          pipe(sink);
          abort();
        },
        onShellError: reject,
        onError: () => {},
      },
    );
  });
}

describe("crews on the player page", () => {
  beforeEach(() => {
    vi.stubEnv("CLASHLENS_CREWS_ENABLED", "true");
    // The page's other reads take a moment, so a quick crews answer comes first.
    mocks.createPythonClient.mockReset().mockReturnValue({
      getPlayer: vi.fn().mockResolvedValue(PLAYER),
      getPlayerSeasons: vi.fn(
        () => new Promise((resolve) => setTimeout(() => resolve([]), 20)),
      ),
    });
    mocks.getPlayerLookup.mockReset().mockResolvedValue({ tag: TAG, state: "tracking" });
    mocks.requestJson.mockReset();
  });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  const CREW_ID = "6f1c2b9e-4a7d-4c1e-9b2a-0d5e8f7a6b3c";
  const OTHER_ID = "0d3f9a1c-5b2e-4c7a-8f6d-2e1b0a9c8d7e";
  const loadCrews = async () =>
    (
      await playerLoader({
        request: new Request("https://clashlens.example/players/%232PP"),
        params: { tag: TAG },
      } as never)
    ).crews;

  it("reads each crew the player is in", async () => {
    mocks.requestJson.mockResolvedValue({
      kind: "player-crews",
      tag: TAG,
      crews: [
        { crew_id: CREW_ID, name: "Red Dawn" },
        { crew_id: OTHER_ID, name: "Owls" },
      ],
    });
    expect(await loadCrews()).toEqual([
      { crewId: CREW_ID, name: "Red Dawn" },
      { crewId: OTHER_ID, name: "Owls" },
    ]);
    expect(mocks.requestJson.mock.calls[0]?.[0]).toBe("/v1/players/%232PP/crews");
  });

  it("reads them on a page that only knows the tag", async () => {
    mocks.createPythonClient.mockReturnValue({
      getPlayer: vi.fn().mockRejectedValue(new PythonApiError(404, { error: "missing" })),
      getPlayerSeasons: vi.fn(
        () => new Promise((resolve) => setTimeout(() => resolve([]), 20)),
      ),
    });
    mocks.getPlayerLookup.mockResolvedValue({
      tag: TAG,
      state: "tracking",
      reason: "profile_rejected",
    });
    mocks.requestJson.mockResolvedValue({
      kind: "player-crews",
      tag: TAG,
      crews: [{ crew_id: CREW_ID, name: "Red Dawn" }],
    });
    expect(await loadCrews()).toEqual([{ crewId: CREW_ID, name: "Red Dawn" }]);
  });

  it("shows nothing for a player in no crew, or when the list is unavailable", async () => {
    mocks.requestJson.mockResolvedValueOnce({
      kind: "player-crews",
      tag: TAG,
      crews: [],
    });
    expect(await renderPlayer()).not.toContain('class="player-crews"');
    mocks.requestJson.mockRejectedValueOnce(
      new PythonApiError(503, { error: "timeout" }),
    );
    const html = await renderPlayer();
    expect(html).toContain("Nova");
    expect(html).not.toContain('class="player-crews"');
  });

  it("leaves the list out rather than wait for a late answer", async () => {
    mocks.requestJson.mockReturnValue(new Promise(() => {}));
    const html = await renderPlayer();
    expect(html).toContain("Nova");
    expect(html).not.toContain('class="player-crews"');
  });

  it("asks for nothing while crews are switched off", async () => {
    vi.stubEnv("CLASHLENS_CREWS_ENABLED", "");
    const html = await renderPlayer();
    expect(mocks.requestJson).not.toHaveBeenCalled();
    expect(html).not.toContain('class="player-crews"');
  });
});
