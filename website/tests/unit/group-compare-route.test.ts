import DOMAIN from "../../../testdata/w6-domain-contract.json";
import { CALENDAR } from "../fixtures/player-route-data";
vi.mock("../../app/services/python-transport.server", () => ({
  requestJson: mocks.requestJson,
}));
import { createElement } from "react";
import { renderToString } from "react-dom/server";
import {
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  leaders,
  mapGroupComparison,
  sortPlayers,
  type CompareSort,
  type GroupComparison,
} from "../../app/lib/group-comparison";

const mocks = vi.hoisted(() => ({
  requireLogin: vi.fn(),
  requestJson: vi.fn(),
}));

vi.mock("../../app/server/auth-guard.server", () => ({
  requireLogin: mocks.requireLogin,
}));
import { loader } from "../../app/pages/data/compare.server";
import GroupCompareRoute from "../../app/pages/compare";
import { PythonApiError } from "../../app/services/python-response.server";
import { worstComparison } from "../fixtures/worst-case-accounts";

const ORIGIN = "https://clashlens.example";
const GROUP_ID = "6c1e3f8a-2a44-4b7d-9c0e-1f2a3b4c5d6e";
const IDENTITY = { provider: "google", providerSubject: "11223344556677889900" } as const;
const DAYS = [
  "2026-08-03T05:00:00+00:00",
  "2026-08-04T05:00:00+00:00",
  "2026-08-05T05:00:00+00:00",
];

function player(overrides: Record<string, unknown> = {}) {
  return {
    tag: "#2PP",
    name: "Prof",
    you: false,
    in_group: true,
    status: "tracking",
    trophies: 5300,
    observed_at: "2026-08-06T12:00:00+00:00",
    age_seconds: 60,
    freshness: "fresh",
    today: { net: 64, gained: 80, lost: 16, attacks: 2, defenses: 1 },
    day_results: [
      { start: DAYS[0], state: "retired", net: null },
      { start: DAYS[1], state: "partial", net: 10 },
      { start: DAYS[2], state: "correcting", net: 40 },
    ],
    counted_days: 1,
    counted_attacks: 2,
    net: 40,
    net_per_day: 40.0,
    vs_group: null,
    attack: {
      count: 2,
      stars: 5,
      destruction: 180,
      three_stars: 1,
      trophies: 56,
      days: 1,
    },
    defense: {
      count: 1,
      stars: 1,
      destruction: 45,
      trophies: 16,
      star_counts: { "0": 0, "1": 1, "2": 0, "3": 0 },
      days: 1,
    },
    ...overrides,
  };
}

function payload(players = [player()]) {
  return {
    kind: "group-comparison",
    limits: DOMAIN.groups,
    calendar: CALENDAR,
    group_id: GROUP_ID,
    name: "Rivals",
    days: 3,
    day_starts: DAYS,
    today_start: "2026-08-06T05:00:00+00:00",
    generated_at: "2026-08-06T12:00:00+00:00",
    season: "1783918800",
    players,
  };
}

function load(path: string) {
  return loader({
    request: new Request(`${ORIGIN}${path}`),
    params: { groupId: path.split("/")[3]?.split("?")[0] },
  } as never) as unknown as Promise<{
    data: Record<string, unknown>;
    init: { status?: number };
  }>;
}

describe("group comparison", () => {
  beforeEach(() => {
    mocks.requireLogin.mockReset().mockResolvedValue(IDENTITY);
    mocks.requestJson.mockReset();
  });

  it("keeps missing results empty instead of zero", () => {
    const comparison = mapGroupComparison(payload());
    expect(comparison?.players[0].days.map((day) => day.net)).toEqual([null, 10, 40]);
    expect(comparison?.players[0].days[0].state).toBe("retired");
    expect(comparison?.players[0].vsGroup).toBeNull();
  });

  it("keeps a player waiting for their Season reset without trophies", () => {
    const waiting = player({ trophies: null, season_reset_pending: true });
    const players = mapGroupComparison(
      payload([waiting, player({ tag: "#8PY" })]),
    )?.players;
    expect(players?.map((p) => [p.trophies, p.seasonResetPending])).toEqual([
      [null, true],
      [5300, false],
    ]);
  });

  it("rejects a response whose days do not match the requested window", () => {
    expect(mapGroupComparison({ ...payload(), days: 7 })).toBeNull();
    expect(mapGroupComparison(payload([player({ day_results: [] })]))).toBeNull();
    expect(mapGroupComparison(payload([player({ status: "inactive" })]))).toBeNull();
  });

  it("reads the signed-in account's group for a supported window only", async () => {
    mocks.requestJson.mockResolvedValue(payload());
    const result = await load(`/account/watchlists/${GROUP_ID}?days=3`);
    expect(result.data.comparison).not.toBeNull();
    expect(mocks.requestJson).toHaveBeenCalledWith(
      `/v1/account/groups/${GROUP_ID}/comparison?days=3`,
      { method: "GET", identity: IDENTITY },
    );
    mocks.requestJson.mockClear();
    mocks.requestJson.mockImplementation(async (path: string) => {
      if (path.endsWith("days=999"))
        throw new PythonApiError(422, { error: "invalid_days" });
      return { ...payload(), days: 7, day_starts: [...DAYS, ...DAYS, DAYS[0]] };
    });
    const fallback = await load(
      `/account/watchlists/${GROUP_ID}?days=999&sort=__proto__`,
    );
    // With no usable sort it opens on the days compared, best gain first.
    expect(fallback.data.sort).toBe("net");
    expect(mocks.requestJson).toHaveBeenCalledTimes(1);
    expect(mocks.requestJson).toHaveBeenLastCalledWith(
      `/v1/account/groups/${GROUP_ID}/comparison?days=7`,
      { method: "GET", identity: IDENTITY },
    );
  });

  it("shows another account's group as not found", async () => {
    mocks.requestJson.mockRejectedValue(
      new PythonApiError(404, { error: "group_not_found" }),
    );
    const result = await load(`/account/watchlists/${GROUP_ID}`);
    expect(result.init.status).toBe(404);
    expect(result.data).toMatchObject({ notFound: true, comparison: null });
  });

  it("explains a group too large to compare", async () => {
    mocks.requestJson.mockRejectedValue(
      new PythonApiError(422, {
        error: "group_too_large",
        detail: "34 players; compare at most 20",
      }),
    );
    const result = await load(`/account/watchlists/${GROUP_ID}`);
    expect(result.data.tooLarge).toBe("34 players; compare at most 20");
  });

  it("returns to the comparison after first-time account setup", async () => {
    mocks.requestJson.mockRejectedValue(
      new PythonApiError(403, { error: "account_not_found" }),
    );
    const thrown = await load(`/account/watchlists/${GROUP_ID}?days=3`).catch(
      (error: unknown) => error,
    );
    expect((thrown as Response).headers.get("Location")).toBe(
      `/account/setup?returnPath=${encodeURIComponent(`/account/watchlists/${GROUP_ID}`)}`,
    );
  });

  it("offers to reload the comparison when it could not be read", async () => {
    const handler = createStaticHandler([
      {
        path: "/account/watchlists/:groupId",
        Component: GroupCompareRoute,
        loader: () => ({
          comparison: null,
          days: 3,
          sort: "net",
          notFound: false,
          tooLarge: null,
          error: { error: { code: "unavailable", message: "Try again later." } },
        }),
      },
    ]);
    const context = await handler.query(
      new Request(`${ORIGIN}/account/watchlists/${GROUP_ID}?days=3&sort=net`),
    );
    if (context instanceof Response) throw new Error("unexpected response");
    const html = renderToString(
      createElement(StaticRouterProvider, {
        router: createStaticRouter(handler.dataRoutes, context),
        context,
      }),
    ).replaceAll("&amp;", "&");
    expect(html).toContain("Comparison unavailable");
    expect(html).toContain(
      `<a href="/account/watchlists/${GROUP_ID}?days=3&sort=net">Try again</a>`,
    );
  });

  it("does not call Python for a malformed group ID", async () => {
    const result = await load("/account/watchlists/not-a-group");
    expect(result.init.status).toBe(404);
    expect(mocks.requestJson).not.toHaveBeenCalled();
  });

  it("shows your own players alongside a group without members", async () => {
    const comparison = worstComparison(3);
    comparison.players = comparison.players.filter((player) => !player.inGroup);
    const html = await renderComparison(comparison);
    expect(html.match(/<th scope="row"/g)).toHaveLength(1);
    expect(html).toContain("not in this watchlist");
    expect(html).not.toContain("No players in this watchlist yet");
  });
});

async function renderComparison(comparison: GroupComparison, sort = "trophies") {
  const handler = createStaticHandler([
    {
      path: "/account/watchlists/:groupId",
      Component: GroupCompareRoute,
      loader: () => ({
        comparison,
        days: comparison.days,
        sort,
        notFound: false,
        tooLarge: null,
        error: null,
      }),
    },
  ]);
  const context = await handler.query(
    new Request(`${ORIGIN}/account/watchlists/${GROUP_ID}`),
  );
  if (context instanceof Response) throw new Error("unexpected response");
  return renderToString(
    createElement(StaticRouterProvider, {
      router: createStaticRouter(handler.dataRoutes, context),
      context,
    }),
  ).replaceAll("<!-- -->", "");
}

describe("group comparison order", () => {
  const names = (comparison: GroupComparison, sort: CompareSort) =>
    sortPlayers(comparison.players, sort).map((p) => p.name);
  const leading = (comparison: GroupComparison, sort: CompareSort) =>
    [...leaders(comparison.players, sort)].map(
      (tag) => comparison.players.find((p) => p.tag === tag)?.name,
    );

  it("sorts by and crowns the biggest total gain, the number shown", () => {
    // Ace gained +280 over 7 counted days, 40 a day; Bea +150 over 3, 50 a
    // day. Ace's total is bigger, so Ace leads Gain.
    const comparison = mapGroupComparison(
      payload([
        player({ tag: "#2QQ", name: "Bea", net: 150, net_per_day: 50, counted_days: 3 }),
        player({ tag: "#2PP", name: "Ace", net: 280, net_per_day: 40, counted_days: 7 }),
      ]),
    );
    if (comparison === null) throw new Error("the payload should map");
    expect(names(comparison, "net")).toEqual(["Ace", "Bea"]);
    expect(leading(comparison, "net")).toEqual(["Ace"]);
  });

  it("sorts a measure by the number it shows and marks who leads it", () => {
    const attack = (threeStars: number, stars: number) => ({
      count: 4,
      stars,
      destruction: 360,
      three_stars: threeStars,
      trophies: 120,
      days: 1,
    });
    // Ace triples more often; Bea gets more stars an attack and gains more;
    // Cy, the Clasher's own player outside the list, has no attacks.
    const comparison = mapGroupComparison(
      payload([
        player({
          tag: "#2QQ",
          name: "Bea",
          attack: attack(2, 10),
          net: 60,
          net_per_day: 20,
        }),
        player({ tag: "#2PP", name: "Ace", attack: attack(3, 9), net_per_day: 10 }),
        player({
          tag: "#2RR",
          name: "Cy",
          you: true,
          in_group: false,
          attack: { ...attack(0, 0), count: 0 },
        }),
      ]),
    );
    if (comparison === null) throw new Error("the payload should map");
    // Attack sorts by the share of triples it shows, not the stars beside it,
    // and a player with no attacks goes last.
    expect(names(comparison, "attack")).toEqual(["Ace", "Bea", "Cy"]);
    expect(leading(comparison, "attack")).toEqual(["Ace"]);
    expect(leading(comparison, "net")).toEqual(["Bea"]);
    // Both held every defense, so no one leads defense.
    expect(leading(comparison, "defense")).toEqual([]);
  });
});
