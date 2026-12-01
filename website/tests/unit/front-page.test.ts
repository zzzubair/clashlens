import { renderStaticRoute } from "../fixtures/static-route";
vi.mock("../../app/services/players.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/players.server")>();
  return {
    ...actual,
    searchPlayers: async (...args: Parameters<typeof actual.searchPlayers>) =>
      mocks.createPythonClient().searchPlayers(...args),
  };
});
import { createElement } from "react";
import { createStaticHandler, RouterContextProvider, useLoaderData } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FrontPage } from "../../app/pages/front";
import type { FrontPageData } from "../../app/lib/dashboard-data";
import { loader as oldGroups } from "../../app/routes/account.groups.redirect";
import { loader as frontLoader } from "../../app/pages/data/home.server";
import { loader as oldDashboard } from "../../app/routes/dashboard.redirect";
import { loader as suggestionLoader } from "../../app/routes/player-search";
import { loader as searchLoader } from "../../app/pages/data/search.server";
import Search from "../../app/pages/search";
import { clearPublicRefreshLimits } from "../../app/server/abuse.server";
import { clientAddressContext } from "../../app/server/client-address.server";
import { PythonApiError } from "../../app/services/python-response.server";

const mocks = vi.hoisted(() => ({
  createPythonClient: vi.fn(),
  navigationState: "idle",
  navigationSubmission: {} as Record<string, unknown>,
}));

vi.mock("react-router", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-router")>();
  return {
    ...actual,
    useNavigation: () => ({
      state: mocks.navigationState,
      ...mocks.navigationSubmission,
    }),
  };
});

vi.mock("../../app/services/python.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python.server")>();
  return { ...actual, createPythonClient: mocks.createPythonClient };
});

const search = {
  kind: "player-search",
  query: "Nova",
  exactTag: null,
  results: [],
  users: [],
  knownOnly: true,
};

function Front() {
  return createElement(FrontPage, {
    data: { kind: "signed-out", ...useLoaderData<FrontPageData>() },
  });
}

// Searches open /search; everything else is the signed-out front page.
async function renderHome(data: object, search: string) {
  const front = { loginAvailable: false, dashboardEnabled: false, error: null, ...data };
  const handler = createStaticHandler([
    { path: "/", Component: Front, loader: () => front },
    { path: "/search", Component: Search, loader: () => data },
  ]);
  const path = search.startsWith("?q=") ? `/search${search}` : `/${search}`;
  const context = await handler.query(new Request(`https://clashlens.example${path}`));
  return renderStaticRoute(handler, context);
}

function visitor(address?: string) {
  const context = new RouterContextProvider();
  context.set(clientAddressContext, address);
  return context;
}

describe("search loading", () => {
  beforeEach(() => {
    mocks.createPythonClient.mockReset();
    clearPublicRefreshLimits();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("searches names for a tag-like word without its # and still offers the tag when search fails", async () => {
    mocks.createPythonClient.mockReturnValue({
      searchPlayers: vi
        .fn()
        .mockRejectedValue(new PythonApiError(429, { error: "rate_limited" })),
    });
    const loaded = await searchLoader({
      request: new Request("https://clashlens.example/search?q=Curry2"),
      context: visitor("203.0.113.9"),
    } as never);
    expect(loaded).not.toBeInstanceOf(Response);
    const html = (await renderHome(loaded, "?q=Curry2")).replaceAll("<!-- -->", "");
    expect(html).toContain('href="/players/%23CURRY2"');
    expect(html).toContain("Open #CURRY2");
  });

  it("keeps a letter-only word a name search and offers it as a player tag", async () => {
    const searchPlayers = vi.fn().mockResolvedValue({ ...search, query: "YQQ" });
    mocks.createPythonClient.mockReturnValue({ searchPlayers });
    const loaded = await searchLoader({
      request: new Request("https://clashlens.example/search?q=YQQ"),
      context: visitor("203.0.113.9"),
    } as never);
    expect(loaded).not.toBeInstanceOf(Response);
    expect(searchPlayers).toHaveBeenCalledTimes(1);
    const html = (await renderHome(loaded, "?q=YQQ")).replaceAll("<!-- -->", "");
    expect(html).toContain('href="/players/%23YQQ"');
    expect(html).toContain("Open #YQQ");

    const name = (
      await renderHome(
        {
          leaderboard: null,
          query: "Ali",
          error: null,
          search: { ...search, query: "Ali" },
        },
        "?q=Ali",
      )
    ).replaceAll("<!-- -->", "");
    expect(name).not.toContain("Open #");
  });

  it("keeps the exact player tag link when another player's name matches the tag", async () => {
    const html = await renderHome(
      {
        leaderboard: null,
        query: "#2PP",
        error: null,
        search: {
          query: "#2PP",
          exactTag: "#2PP",
          users: [],
          results: [{ tag: "#2PY", name: "#2PP", clan: "Test clan", trophies: 5000 }],
        },
      },
      "?q=%232PP",
    );
    expect(html).toContain('href="/players/%232PP"');
    expect(html).not.toContain('href="/players/%232PY"');
  });

  it("says a complete #tag with letters the game never uses is not a tag", async () => {
    const query = "#ZZZZZZZZ";
    const html = (
      await renderHome(
        { leaderboard: null, query, error: null, search: { ...search, query } },
        "?q=%23ZZZZZZZZ",
      )
    ).replaceAll("<!-- -->", "");
    expect(html).toContain(
      "#ZZZZZZZZ is not a Clash of Clans player tag. Tags use only 0, 2, 8, 9 and the letters P, Y, L, Q, G, R, J, C, U and V.",
    );
    expect(html).not.toContain("Enter a full #tag");
  });

  it("shows a failed search as an error", async () => {
    mocks.createPythonClient.mockReturnValue({
      searchPlayers: vi
        .fn()
        .mockRejectedValue(new PythonApiError(429, { error: "rate_limited" })),
    });
    const result = await searchLoader({
      request: new Request("https://clashlens.example/search?q=Nova"),
      context: visitor("203.0.113.9"),
    } as never);
    expect("search" in result && result.search).toBeNull();
    expect("error" in result && result.error?.error.code).toBe("rate_limited");
  });

  it("gives one visitor 60 searches a minute across the search page and the header box", async () => {
    vi.useFakeTimers({ now: new Date("2026-10-25T12:00:00Z"), toFake: ["Date"] });
    const searchPlayers = vi.fn().mockResolvedValue(search);
    mocks.createPythonClient.mockReturnValue({ searchPlayers });
    const page = (address?: string) =>
      searchLoader({
        request: new Request("https://clashlens.example/search?q=Nova"),
        context: visitor(address),
      } as never);
    const box = (address?: string) =>
      suggestionLoader({
        request: new Request("https://clashlens.example/resources/players/search?q=Nova"),
        context: visitor(address),
      } as never);

    for (let index = 0; index < 30; index += 1) {
      expect(await page("203.0.113.9")).toMatchObject({ search, error: null });
      expect((await box("203.0.113.9")).status).toBe(200);
    }
    expect(searchPlayers).toHaveBeenCalledTimes(60);

    const refused = await box("203.0.113.9");
    expect(refused.status).toBe(429);
    expect(refused.headers.get("Retry-After")).toBe("60");
    expect(await refused.json()).toMatchObject({
      query: "Nova",
      search: null,
      error: { error: { code: "rate_limited", retryAfterSeconds: 60 } },
    });
    expect(await page("203.0.113.9")).toMatchObject({
      data: { search: null, error: { error: { code: "rate_limited" } } },
      init: { status: 429 },
    });
    expect(searchPlayers).toHaveBeenCalledTimes(60);

    // No known address asks nothing; another address has its own allowance.
    expect((await box()).status).toBe(503);
    expect((await box("203.0.113.10")).status).toBe(200);
    expect(searchPlayers).toHaveBeenCalledTimes(61);

    vi.setSystemTime(new Date("2026-10-25T12:01:00Z"));
    expect((await box("203.0.113.9")).status).toBe(200);
    expect(searchPlayers).toHaveBeenCalledTimes(62);
  });

  it("asks nothing for an empty search", async () => {
    const result = await searchLoader({
      request: new Request("https://clashlens.example/search?q=%20"),
    } as never);
    expect(result).toEqual({ search: null, query: "", error: null });
    expect(mocks.createPythonClient).not.toHaveBeenCalled();
  });

  it("forwards an old front-page search link to the search page", async () => {
    await expect(
      frontLoader({
        request: new Request("https://clashlens.example/?q=Nova%20Star"),
      } as never),
    ).rejects.toSatisfy(
      (response: Response) =>
        response.status === 302 &&
        response.headers.get("Location") === "/search?q=Nova+Star",
    );
  });
});

it("submitting a normalized exact tag opens its automatic lookup page", async () => {
  for (const query of ["%20%23lqqp%20", "%23lqqp"]) {
    await expect(
      searchLoader({
        request: new Request(`https://clashlens.example/search?q=${query}`),
      } as never),
    ).rejects.toSatisfy((response: unknown) => {
      expect(response).toBeInstanceOf(Response);
      expect((response as Response).status).toBe(302);
      expect((response as Response).headers.get("Location")).toBe("/players/%23LQQP");
      return true;
    });
  }
});

it.each([
  [oldDashboard, "/dashboard?player=%232PP", "/?player=%232PP"],
  [oldDashboard, "/dashboard", "/"],
  [oldGroups, "/account/groups", "/account/watchlists"],
  [oldGroups, "/account/groups/add/2PP", "/account/watchlists/add/2PP"],
  [
    oldGroups,
    "/account/groups/6c1e3f8a-2a44-4b7d-9c0e-1f2a3b4c5d6e?days=3",
    "/account/watchlists/6c1e3f8a-2a44-4b7d-9c0e-1f2a3b4c5d6e?days=3",
  ],
])("keeps an old link working: %#", (loader, from, to) => {
  let response: unknown;
  try {
    loader({ request: new Request(`https://clashlens.example${from}`) } as never);
  } catch (thrown) {
    response = thrown;
  }
  expect((response as Response).status).toBe(301);
  expect((response as Response).headers.get("Location")).toBe(to);
});
