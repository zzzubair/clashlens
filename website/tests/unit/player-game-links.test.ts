import { playerPage } from "../fixtures/player-route-data";
vi.mock("../../app/services/leaderboard.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/leaderboard.server")>();
  return {
    ...actual,
    getTrackedLeaderboard: async (
      ...args: Parameters<typeof actual.getTrackedLeaderboard>
    ) => mocks.createPythonClient().getTrackedLeaderboard(...args),
  };
});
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
  RouterContextProvider,
  StaticRouterProvider,
} from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  createPythonClient: vi.fn(),
  getPlayerLookup: vi.fn(),
}));

vi.mock("../../app/services/player-lookup.server", () => ({
  getPlayerLookup: mocks.getPlayerLookup,
  startPlayerLookup: vi.fn(),
}));

vi.mock("../../app/services/past-seasons.server", () => ({
  getPastSeasons: vi.fn().mockResolvedValue([]),
}));

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return { ...actual, createPythonClient: mocks.createPythonClient };
});

import type { PlayerPage } from "../../app/lib/contracts";
import { copyArmyLink, playerProfileLink } from "../../app/lib/game-links";
import PlayerRoute, { loader as playerLoader } from "../../app/routes/player";
import { clientAddressContext } from "../../app/server/client-address.server";
import { PythonApiError } from "../../app/services/python-response.server";

const TAG = "#PC2QRC9QY";
const PLAYER_LINK =
  "https://link.clashofclans.com/en?action=OpenPlayerProfile&amp;tag=%23PC2QRC9QY";

const page = (clan: string, clanTag: string | null) =>
  playerPage({
    tag: TAG,
    name: "VANGUARD",
    clan,
    clanTag,
    observedAt: "2026-10-23T12:00:00Z",
  });

// Only the first HTML sent, which is all a browser without JavaScript shows,
// or with `streamed`, the page once everything streaming in has arrived.
async function renderPlayer(
  streamed = false,
  { tag = TAG, address }: { tag?: string; address?: string } = {},
): Promise<string> {
  const url = `https://clashlens.example/players/${encodeURIComponent(tag)}`;
  const context = new RouterContextProvider();
  context.set(clientAddressContext, address);
  const data = await playerLoader({
    request: new Request(url),
    params: { tag },
    context,
  } as never);
  const handler = createStaticHandler([
    { path: "/players/:tag", Component: PlayerRoute, loader: () => data },
  ]);
  const routed = await handler.query(new Request(url));
  if (routed instanceof Response) throw new Error("unexpected route response");
  const router = createStaticRouter(handler.dataRoutes, routed);
  return new Promise((resolve, reject) => {
    const sink = new PassThrough();
    let html = "";
    sink.on("data", (chunk) => (html += chunk));
    sink.on("end", () => resolve(html.replaceAll("<!-- -->", "")));
    const { pipe, abort } = renderToPipeableStream(
      createElement(StaticRouterProvider, { router, context: routed }),
      {
        onShellReady: () => {
          if (streamed) return;
          pipe(sink);
          abort();
        },
        onAllReady: () => {
          if (streamed) pipe(sink);
        },
        onShellError: reject,
        onError: () => {},
      },
    );
  });
}

const header = (html: string) =>
  html.match(/<header class="player-hero"[^>]*>.*?<\/p>/s)?.[0];
// The clan opens with its word, before the name.
const CLAN = '<span class="player-clan"><span class="player-clan-label">Clan</span>';

describe("in-game links", () => {
  it("opens the player's profile by tag, keeping the #", () => {
    expect(playerProfileLink(TAG)).toBe(
      "https://link.clashofclans.com/en?action=OpenPlayerProfile&tag=%23PC2QRC9QY",
    );
    expect(copyArmyLink("u1x2-3")).toBe(
      "https://link.clashofclans.com/en?action=CopyArmy&army=u1x2-3",
    );
  });
});

describe("the player page header", () => {
  beforeEach(() => {
    vi.stubEnv("CLASHLENS_CREWS_ENABLED", "");
    mocks.getPlayerLookup.mockReset().mockResolvedValue({ tag: TAG, state: "tracking" });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  // The private API names another clan as the player's right now, as a page
  // that asks for it would be told.
  const liveClanAnswers = () => {
    vi.stubEnv("CLASHLENS_PYTHON_API_URL", "http://python-fixture.test/");
    vi.stubEnv(
      "CLASHLENS_PYTHON_HMAC_SECRET_B64",
      "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
    );
    const asked = vi.fn<typeof fetch>(async () =>
      Response.json({
        tag: TAG,
        live: true,
        clan: { name: "Titans3.0", tag: "#2CLAN" },
      }),
    );
    vi.stubGlobal("fetch", asked);
    return asked;
  };

  const tracked = (player: PlayerPage) =>
    mocks.createPythonClient.mockReset().mockReturnValue({
      getPlayer: vi.fn().mockResolvedValue(player),
      getPlayerSeasons: vi.fn().mockResolvedValue([]),
      getTrackedLeaderboard: vi.fn().mockResolvedValue({
        entries: [{ rank: 130, tag: TAG, resetRank: 150 }],
      }),
    });

  it("links the tag into the game and shows the saved clan as plain text first", async () => {
    tracked(page("Titans2.0", "#2CLAN"));
    const html = header(await renderPlayer());
    // The name stays plain, so the link's mark is not read as part of it.
    expect(html).toContain("<h1><bdi>VANGUARD</bdi></h1>");
    expect(html).toContain(
      `<a class="game-link player-tag prominent" href="${PLAYER_LINK}" target="_blank" ` +
        `rel="noopener noreferrer" aria-label="Open VANGUARD in Clash of Clans" ` +
        `title="Open in Clash of Clans"><bdi>${TAG}</bdi><svg`,
    );
    expect(html).toContain(`${CLAN}<bdi>Titans2.0</bdi></span>`);
    expect(html).not.toContain("OpenClanProfile");
  });

  it("shows no clan link for a player in no clan", async () => {
    tracked(page("", null));
    const html = header(await renderPlayer());
    expect(html).toContain(PLAYER_LINK);
    expect(html).not.toContain("player-clan");
    expect(html).not.toContain("OpenClanProfile");
  });

  it("shows the newest profile's saved clan as plain text for a player off the board", async () => {
    liveClanAnswers();
    mocks.createPythonClient.mockReset().mockReturnValue({
      getPlayer: vi.fn().mockRejectedValue(new PythonApiError(404, { error: "missing" })),
      getPlayerSeasons: vi.fn().mockResolvedValue([]),
    });
    mocks.getPlayerLookup.mockResolvedValue({
      tag: TAG,
      state: "not_in_legend",
      profile: {
        name: "VANGUARD",
        clan: "Titans2.0",
        clan_tag: "#2CLAN",
        trophies: 4900,
      },
    });
    const html = header(await renderPlayer(true, { address: "203.0.113.9" }));
    expect(html).toContain(`href="${PLAYER_LINK}"`);
    expect(html).toContain(`${CLAN}<bdi>Titans2.0</bdi></span>`);
    expect(html).not.toContain("OpenClanProfile");
  });

  it("reads neither a live rank nor a live clan, as only trophies and battles are live (issue #739)", async () => {
    const asked = liveClanAnswers();
    const client = tracked(page("Titans2.0", "#2CLAN"));
    const html = await renderPlayer(true, { address: "203.0.113.9" });
    expect(header(html)).toContain(`${CLAN}<bdi>Titans2.0</bdi></span>`);
    expect(html).not.toContain("Live rank");
    expect(client().getTrackedLeaderboard).not.toHaveBeenCalled();
    const urls = asked.mock.calls.map(([input]) => String(input));
    expect(urls.some((url) => url.endsWith("/clan"))).toBe(false);
  });
});
