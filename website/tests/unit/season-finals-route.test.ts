import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  RouterContextProvider,
  StaticRouterProvider,
} from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ requestJson: vi.fn(), readLoginIdentity: vi.fn() }));
vi.mock("../../app/services/python-transport.server", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../app/services/python-transport.server")
  >()),
  requestJson: mocks.requestJson,
}));
vi.mock("../../app/server/config.server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../app/server/config.server")>()),
  getWebsiteConfig: () => ({}),
}));
vi.mock("../../app/server/actions.server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../app/server/actions.server")>()),
  readLoginIdentity: mocks.readLoginIdentity,
}));

import SeasonFinals, { loader } from "../../app/routes/season-finals";
import { allowSearch } from "../../app/server/abuse.server";
import { clientAddressContext } from "../../app/server/client-address.server";
import { PythonApiError } from "../../app/services/python-response.server";

const IDENTITY = { provider: "google", providerSubject: "nova" };
const NOVEMBER = {
  official_season_id: "1759726800",
  season_start: "2025-10-06T05:00:00+00:00",
  season_end: "2025-11-03T05:00:00+00:00",
  published: true,
};
const DECEMBER = {
  official_season_id: "1762146000",
  season_start: "2025-11-03T05:00:00+00:00",
  season_end: "2025-12-01T05:00:00+00:00",
  published: false,
};
const JANUARY = {
  official_season_id: "1764565200",
  season_start: "2025-12-01T05:00:00+00:00",
  season_end: "2025-12-29T05:00:00+00:00",
  published: true,
};
const NOVEMBER_BOARD = {
  seasons: [JANUARY, DECEMBER, NOVEMBER],
  season: NOVEMBER,
  last_rank: 61,
  page: 1,
  page_size: 50,
  page_count: 2,
  entries: [
    { rank: 3, tag: "#Y0009", name: "Nova", trophies: 6025, has_page: false },
    { rank: 12, tag: "#Q0002", name: "Old Nova", trophies: 5924, has_page: true },
  ],
  search: null,
};
const NOT_FOUND = new PythonApiError(404, { error: "not_found" });

let board: unknown;
let mine: unknown;
beforeEach(() => {
  board = NOVEMBER_BOARD;
  mine = {
    players: [
      { tag: "#Q0002", name: "Nova", rank: 12, trophies: 5924 },
      { tag: "#2PP", name: "Nova Two", rank: null, trophies: null },
    ],
  };
  mocks.readLoginIdentity.mockReset().mockResolvedValue(IDENTITY);
  mocks.requestJson.mockReset().mockImplementation(async (path: string) => {
    const answer = path.startsWith("/v1/account/") ? mine : board;
    const found = typeof answer === "function" ? answer(path) : answer;
    if (found instanceof Error) throw found;
    return found;
  });
});

async function render(query = "", address = "203.0.113.9") {
  const handler = createStaticHandler([
    { path: "/leaderboards/tracked/finals", Component: SeasonFinals, loader },
  ]);
  const requestContext = new RouterContextProvider();
  requestContext.set(clientAddressContext, address);
  const context = await handler.query(
    new Request(`https://clashlens.example/leaderboards/tracked/finals${query}`),
    { requestContext },
  );
  if (context instanceof Response) throw new Error("unexpected redirect");
  const html = renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
      hydrate: false,
    }),
  ).replaceAll("<!-- -->", "");
  const section = html.match(/<section class="my-finishes".*?<\/section>/)?.[0];
  return { html, section, status: context.statusCode };
}

it("lists Current season, then Seasons newest first, and marks the one whose list is missing", async () => {
  const { html } = await render();
  expect([...html.matchAll(/<option[^>]*>([^<]*)</g)].map((match) => match[1])).toEqual([
    "Current season",
    "1 Dec – 28 Dec 2025",
    "3 Nov – 30 Nov 2025 (not available)",
    "6 Oct – 2 Nov 2025",
  ]);
  expect(html).toMatch(/ended <time[^>]+dateTime="2025-11-03T05:00:00\+00:00"/);
});

it("shows each linked player by tag, and says only that an absent one is not in the list", async () => {
  const { html, section } = await render();
  expect(section).toContain(
    'href="/leaderboards/tracked/finals?season=1759726800&amp;rank=12"',
  );
  expect(section).toMatch(/Nova<\/bdi>.*#12<.*5,924/);
  expect(section).toMatch(/Nova Two<\/bdi><span[^>]*>Not in this list</);
  expect(html).not.toMatch(/unranked/i);
  const rows = html.split('<tr class="leaderboard-row"').slice(1);
  expect(rows.map((row) => row.includes(">You<"))).toEqual([false, true]);
});

it("shows the tags of linked players who share a name, and only theirs", async () => {
  mine = {
    players: [
      { tag: "#Q0002", name: "Nova", rank: 12, trophies: 5924 },
      { tag: "#8PP", name: "Nova", rank: null, trophies: null },
      { tag: "#2PP", name: "Nova Two", rank: 40, trophies: 5800 },
    ],
  };
  const { section } = await render();
  const shown = [...section!.matchAll(/>(#[0-9]*[A-Z][0-9A-Z]*)</g)];
  expect(shown.map((match) => match[1])).toEqual(["#Q0002", "#8PP"]);
});

it("is named End of Season Leaderboard with no tab beside Live and At Reset, and offers a player search in place of a rank box", async () => {
  const { html } = await render();
  expect(html).toContain('<h1 id="leaderboard-title">End of Season Leaderboard</h1>');
  expect(html).toMatch(/<option[^>]* selected="">6 Oct – 2 Nov 2025</);
  expect(html).not.toMatch(/>(Live|At Reset|End of Season)<\/a>/);
  expect(html).toContain('type="search"');
  expect(html).not.toContain('type="number"');
  expect(html).toContain('<input type="hidden" name="season" value="1759726800"/>');
});

it("lists matches from the whole Season, each opening its own row, and says when there are none", async () => {
  const found = { rank: 90321, tag: "#Y0082", name: "Far Nova", trophies: 4911 };
  board = (path: string) => {
    expect(path).toContain("q=far+nova");
    return { ...NOVEMBER_BOARD, search: { has_more: false, results: [found] } };
  };
  const { html } = await render("?season=1759726800&q=+far+nova+");
  expect(html).toMatch(
    /href="[^"]*season=1759726800&amp;rank=90321".*Far Nova.*#Y0082.*Rank 90,321.*4,911 trophies/,
  );
  board = { ...NOVEMBER_BOARD, search: { has_more: false, results: [] } };
  expect((await render("?q=nobody")).html).toContain(
    "No players in this Season’s list match “nobody”.",
  );
});

it("opens a player's page only when Clash Lens already has them, so reading a list never starts tracking", async () => {
  const { html } = await render();
  expect(html).toContain('href="/players/%23Q0002"');
  expect(html).not.toContain("/players/%23Y0009");
});

it("says a missing list is not available and says nothing about the Clasher's players", async () => {
  board = {
    ...NOVEMBER_BOARD,
    season: DECEMBER,
    last_rank: 0,
    page_count: 1,
    entries: [],
  };
  mine = { players: null };
  const { html, section, status } = await render("?season=1762146000");
  expect(status).toBe(200);
  expect(html).toContain("Final standings not available");
  expect(section).toBeUndefined();
  expect(html).not.toMatch(/Not in this list|Nova/);
});

it("says so when no list has been saved at all", async () => {
  board = {
    ...NOVEMBER_BOARD,
    seasons: [],
    season: null,
    last_rank: 0,
    page_count: 1,
    entries: [],
  };
  const { html, status } = await render();
  expect(status).toBe(200);
  expect(html).toContain("No final standings saved yet");
  expect(html).not.toContain("<select");
});

it.each([
  ["signed out", () => mocks.readLoginIdentity.mockResolvedValue(null)],
  [
    "signed in without an account",
    () => (mine = new PythonApiError(403, { error: "account_not_found" })),
  ],
  ["signed in with no linked player", () => (mine = { players: [] })],
])("shows the public board without My finishes when %s", async (_who, arrange) => {
  arrange();
  const { html, section } = await render();
  expect(section).toBeUndefined();
  expect(html).toContain("5,924");
  expect(html).not.toContain(">You<");
});

it("keeps the board, and calls nobody absent, when the Clasher's finishes fail to load", async () => {
  mine = new PythonApiError(503, { error: "unavailable" });
  const { html, section } = await render();
  expect(section).toContain("Couldn’t load your finishes");
  expect(section).not.toContain("Not in this list");
  expect(html).toContain("5,924");
});

it("answers a page past the end with the last rank, and an unknown Season with not found", async () => {
  board = (path: string) => (path.includes("page=1&") ? NOVEMBER_BOARD : NOT_FOUND);
  const past = await render("?season=1759726800&page=9");
  expect(past.status).toBe(404);
  expect(past.html).toContain("This list has no such page");
  expect(past.html).toContain("Its last rank is 61.");
  board = NOT_FOUND;
  expect((await render("?season=1")).status).toBe(404);
});

it("counts a name search against the visitor's limit, and never asks a refused one", async () => {
  while (allowSearch("198.51.100.7"));
  const { html, status } = await render("?season=1759726800&q=nova", "198.51.100.7");
  expect(status).toBe(429);
  expect(html).toContain("Requests are temporarily limited. Try again shortly.");
  expect(html).toContain("Old Nova");
  expect(mocks.requestJson.mock.calls.map(([path]) => path).join()).not.toContain("nova");
  expect((await render("?season=1759726800", "198.51.100.7")).status).toBe(200);
});
