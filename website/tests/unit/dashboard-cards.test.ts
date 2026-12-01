import { loginConfig } from "../fixtures/login-config";
import cases from "../../../testdata/w6-presentation-parity.json";
import DOMAIN from "../../../testdata/w6-domain-contract.json";
import {
  HOUR,
  DAY,
  ANCHOR,
  SEASON_ID,
  NOW,
  MAIN,
  TUNDRA,
  iso,
  dayStart,
  mainPage,
  tundraPage,
  suppliedSeason,
} from "../fixtures/dashboard-player";
import { CALENDAR } from "../fixtures/player-route-data";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  getWebsiteConfig: vi.fn(),
  readLoginIdentity: vi.fn(),
}));

vi.mock("../../app/server/config.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/config.server")>();
  return { ...actual, getWebsiteConfig: mocks.getWebsiteConfig };
});

vi.mock("../../app/server/actions.server", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../app/server/actions.server")>();
  return { ...actual, readLoginIdentity: mocks.readLoginIdentity };
});
import { CARDS, serializeSettings, type CardId } from "../../app/lib/dashboard";
import { around, type CardDataSet, type CardReads } from "../../app/lib/dashboard-cards";
import type { DashboardLoaderData } from "../../app/lib/dashboard-data";
import { loader } from "../../app/pages/data/home.server";

const ORIGIN = "https://clashlens.example";
const IDENTITY = { provider: "google", providerSubject: "11223344556677889900" } as const;
const TEST_SECRET = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8";
/** The Season started at this Reset; the page is read on Day 9 at 09:30 UTC. */
const ALT = "#2PP8QLY0";
const AVA = "#9YJ2C0QL";
const BO = "#YQ2LPJ80";
const CY = "#QL8YPJ20";
const CLAN_MATES = "0f6c1d8e-7b2a-4c3d-9e5f-1a2b3c4d5e6f";
const ALPHA = "6a7b8c9d-0e1f-4a2b-8c3d-4e5f6a7b8c9d";
const BOARD_SIZE = 9000;

/** A timestamp as Python writes it. */
/** A valid player tag for a board place nobody else holds. */
const rankTag = (rank: number) =>
  `#JC${[...String(rank)].map((digit) => "0289PYLQGR"[Number(digit)]).join("")}`;

const LIVE_LINES: Record<number, number> = {
  10: 6100,
  50: 5800,
  100: 5650,
  200: 5420,
  500: 5250,
  1000: 5100,
  5000: 5010,
};
const RESET_LINES: Record<number, Record<number, number>> = {
  8: { 10: 6050, 50: 5780, 100: 5630, 200: 5400, 500: 5230, 1000: 5090, 5000: 5005 },
  1: { 200: 5120 },
};

/** The selected account's rank and trophies on each saved Reset board, as its days say. */
const MAIN_BOARD: Record<number, [rank: number, trophies: number]> = {
  1: [900, 5044],
  2: [700, 5114],
  3: [760, 5114],
  4: [800, 5122],
  5: [500, 5186],
  6: [520, 5188],
  8: [318, 5324],
};

function boardEntry(rank: number, day: number | null) {
  const mine = day === null ? undefined : python.mainBoard[day];
  const tag =
    (day === null ? python.liveMoves[0]?.[rank] : undefined) ??
    ((day === null && rank === python.liveRank) || mine?.[0] === rank
      ? MAIN
      : rank === 315
        ? TUNDRA
        : rankTag(rank));
  const lines = day === null ? LIVE_LINES : (RESET_LINES[day] ?? {});
  return {
    position: rank,
    tag,
    name: tag === MAIN ? "Lens Main" : tag === TUNDRA ? "Tundra" : `Player ${rank}`,
    clan: null,
    trophies:
      (mine?.[0] === rank ? mine[1] : undefined) ??
      lines[rank] ??
      (day === null ? 5450 : 5414) - 5 * (rank - 300),
    observed_at: iso(NOW - 3 * 60_000),
    age_seconds: 180,
    freshness: "fresh",
    confidence: day === null ? "eligible" : "confirmed",
    public_confidence: "high",
    official_rank: null,
    tied: false,
  };
}

/** Where `tag` stands on the live board. */
function livePlace(tag: string) {
  const moved = Object.entries(python.liveMoves[0] ?? {}).find(([, at]) => at === tag);
  if (moved) return Number(moved[0]);
  if (tag === MAIN) return python.liveRank;
  return Number([...tag.slice(3)].map((letter) => "0289PYLQGR".indexOf(letter)).join(""));
}

/** GET /v1/leaderboards/{live,frozen}, as Python pages it. */
function leaderboard(query: URLSearchParams) {
  const limit = Number(query.get("limit"));
  const dayNumber = query.get("season_day_number");
  const day = dayNumber === null ? null : Number(dayNumber);
  // A focused read is the page holding the player, with 5 places either side.
  const focusTag = query.get("focus_tag");
  const focus = focusTag === null ? null : livePlace(focusTag);
  const offset =
    focus === null
      ? Number(query.get("offset"))
      : Math.floor((focus - 1) / limit) * limit;
  const first = Math.max(
    1,
    focus === null ? offset + 1 : Math.min(offset + 1, focus - 5),
  );
  const last = Math.min(
    BOARD_SIZE,
    focus === null ? offset + limit : Math.max(offset + limit, focus + 5),
  );
  const observed = iso(NOW - 3 * 60_000);
  const pages = Math.ceil(BOARD_SIZE / limit);
  return {
    kind: day === null ? "live" : "frozen",
    ...(day === null ? { calendar: CALENDAR, focus_neighbors: 5 } : {}),
    generated_at: iso(NOW),
    ...(day === null
      ? {
          source_observations: {
            oldest_observed_at: observed,
            newest_observed_at: observed,
            stale_count: 0,
          },
        }
      : {
          official_season_id: SEASON_ID,
          season_day_number: day,
          reset_at: iso(dayStart(day) + DAY),
          season_start_at: iso(ANCHOR),
          season_end_at: iso(ANCHOR + 28 * DAY),
          previous_snapshot: null,
          next_snapshot: null,
        }),
    tracked_population: BOARD_SIZE,
    total_entries: BOARD_SIZE,
    page: offset / limit + 1,
    page_size: limit,
    page_count: pages,
    has_previous: offset > 0,
    has_next: offset / limit + 1 < pages,
    coverage: {
      state: "partial",
      tracked_players: BOARD_SIZE,
      measured_percent: 50,
      note: "Tracked players.",
    },
    provenance: {
      source: "test",
      observed_at: observed,
      freshness: "fresh",
      confidence: "partial",
      coverage: "partial",
      version: "test-v1",
    },
    quality_states: [],
    entries: Array.from({ length: last - first + 1 }, (_, index) =>
      boardEntry(first + index, day),
    ),
  };
}

/** The 7 finished days the group comparison covers. */
const COMPARED_DAYS = Array.from({ length: 7 }, (_, index) => iso(dayStart(2 + index)));

const ATTACKS = { count: 56, stars: 150, destruction: 5000, three_stars: 28 };

/** One player in GET /v1/account/groups/{id}/comparison, as Python sends it. */
function compared(
  tag: string,
  name: string,
  netPerDay: number,
  changes: Record<string, unknown> = {},
) {
  return {
    tag,
    name,
    you: false,
    in_group: true,
    status: "tracking",
    trophies: 5300,
    season_reset_pending: false,
    observed_at: null,
    age_seconds: null,
    freshness: null,
    today: null,
    day_results: COMPARED_DAYS.map((start) => ({
      start,
      state: "complete",
      net: netPerDay,
    })),
    counted_days: 7,
    counted_attacks: 56,
    net: netPerDay * 7,
    net_per_day: netPerDay,
    vs_group: null,
    attack: { ...ATTACKS, trophies: 1960, days: 7 },
    defense: {
      count: 56,
      stars: 140,
      destruction: 5000,
      trophies: 1680,
      star_counts: { "0": 0, "1": 0, "2": 0, "3": 0 },
      days: 7,
    },
    ...changes,
  };
}

function comparison() {
  return {
    kind: "group-comparison",
    limits: DOMAIN.groups,
    calendar: CALENDAR,
    group_id: CLAN_MATES,
    name: "Clan mates",
    days: 7,
    day_starts: COMPARED_DAYS,
    today_start: iso(dayStart(9)),
    generated_at: iso(NOW),
    season: SEASON_ID,
    players: [
      compared(MAIN, "Lens Main", 38, { you: true, in_group: false }),
      compared(AVA, "Ava", 52, { trophies: 5510 }),
      // Battles of a partial day count in the totals but not in its counted days.
      // Bo attacked on 5 of the 7 days.
      compared(BO, "Bo", 12, {
        day_results: COMPARED_DAYS.map((start, index) =>
          index === 6
            ? { start, state: "partial", net: null }
            : { start, state: "complete", net: 12 },
        ),
        counted_days: 6,
        net: 72,
        attack: { ...ATTACKS, count: 10, three_stars: 5, trophies: 280, days: 5 },
      }),
      // Another linked account outside the group, and a member who left Legend I.
      compared(ALT, "Lens Alt", 90, { you: true, in_group: false }),
      compared(CY, "Cy", 99, { status: "not_in_legend" }),
    ],
  };
}

function linked(tag: string, changes: Record<string, unknown> = {}) {
  return {
    tag,
    name: "Lens Main",
    clan: null,
    state: "tracking",
    reason: null,
    trophies: 5370,
    season_reset_pending: false,
    rank: 316,
    league: null,
    today: { net: 55, attacks: 2, defenses: 1 },
    ...changes,
  };
}

const GROUPS = [
  {
    group_id: ALPHA,
    name: "Alpha",
    tags: [TUNDRA],
    players: [],
    created_at: "2026-10-01T10:00:00+00:00",
  },
  {
    group_id: CLAN_MATES,
    name: "Clan mates",
    tags: [AVA, BO, CY],
    players: [],
    created_at: "2026-09-01T10:00:00+00:00",
  },
];

const defense = (stars: number, trophyChange: number, yours = false) => ({
  stars,
  trophy_change: trophyChange,
  yours,
});

const hit = (stars: number, destruction: number, trophies: number, minutes: number) => ({
  stars,
  destruction_percentage: destruction,
  trophy_change: trophies,
  battle_timestamp: iso(dayStart(9) + 2 * HOUR + minutes * 60_000),
});

/** What GET /v1/players/{tag}/today returns on Day 9 for today's two attacks. */
const TODAY = {
  calendar: {
    ...CALENDAR,
    as_of: iso(NOW),
    day_start: iso(dayStart(9)),
    day_end: iso(dayStart(10)),
    season_start: iso(ANCHOR),
    season_end: iso(ANCHOR + 28 * DAY),
    day_number: 9,
  },
  tag: MAIN,
  rank_range: { best: 95, worst: 760 },
  projected_rank: 240,
  open_defenses: 7,
  automatic_defense_each: 21,
  board_computed_at: iso(NOW - 15 * 60_000),
  opponents: [
    {
      tag: BO,
      name: "Bo",
      reset_trophies: 5688,
      hit: hit(2, 88, 31, 25),
      // Held 1 of 4, 151 trophies given up; 41% and 36 a defense at similar trophies.
      legends_held: { held: 41, defenses: 100, lost: 3600 },
      defenses: [
        defense(3, -40),
        defense(2, -31, true),
        defense(3, -40),
        defense(3, -40),
      ],
      observed_at: iso(NOW - 12 * 60_000),
    },
    {
      tag: AVA,
      name: "Ava",
      reset_trophies: 5712,
      hit: hit(3, 100, 40, 10),
      // Held 5 of 6, 90 trophies given up; 41% and 36 a defense at similar trophies.
      legends_held: { held: 41, defenses: 100, lost: 3600 },
      defenses: [
        defense(1, -10),
        defense(1, -10),
        defense(3, -40, true),
        defense(1, -10),
        defense(2, -20),
        defense(0, 0),
      ],
      observed_at: iso(NOW - 4 * 60_000),
    },
  ],
};

const outcome = (battles: number, three_stars: number, trophies: number) => ({
  battles,
  three_stars,
  trophies,
});

/** What GET /v1/players/{tag}/armies returns for Days 2–8. */
function armies(lens: string, days: number) {
  const covered_days = Array.from({ length: days }, (_, index) =>
    iso(dayStart(9 - days + index)),
  );
  return lens === "defense"
    ? {
        tag: MAIN,
        lens,
        calendar: CALENDAR,
        days,
        covered_days,
        rows: [
          {
            type_id: 3,
            name: "Thrower",
            ...outcome(5, 2, 170),
            legends: outcome(1000, 710, 37000),
          },
          {
            type_id: 4,
            name: "Hydra",
            ...outcome(3, 3, 120),
            legends: outcome(800, 400, 26400),
          },
        ],
        total: outcome(8, 5, 290),
        legends_total: outcome(20000, 9600, 640000),
      }
    : {
        tag: MAIN,
        lens,
        calendar: CALENDAR,
        days,
        covered_days,
        rows: [
          {
            type_id: 3,
            name: "Thrower",
            ...outcome(16, 12, 600),
            legends: { battles: 1000, three_stars: 500 },
          },
        ],
        total: outcome(16, 12, 600),
      };
}

/** The fake Python service: what it holds, and every request it was sent. */
const python = {
  preferences: {} as Record<string, unknown>,
  pages: {} as Record<string, unknown>,
  groups: GROUPS as unknown[],
  liveRank: 316,
  mainBoard: MAIN_BOARD,
  /** Live places held by someone other than usual; each read focused on you moves on to the next. */
  liveMoves: [] as Record<number, string>[],
  /** Paths ending in one of these answer 503. */
  down: [] as string[],
  requests: [] as { path: string; query: Record<string, string> }[],
};

function answer(url: URL): [status: number, body: unknown] {
  const path = decodeURIComponent(url.pathname);
  python.requests.push({ path, query: Object.fromEntries(url.searchParams) });
  if (python.down.some((end) => path.endsWith(end)))
    return [503, { error: "unavailable" }];
  if (path === "/v1/account")
    return [
      200,
      {
        username: "nova88",
        display_name: "Nova",
        preferences: python.preferences,
        providers: ["google"],
      },
    ];
  if (path === "/v1/users/nova88")
    return [
      200,
      {
        username: "nova88",
        display_name: "Nova",
        calendar: CALENDAR,
        // The linked list holds an older reading than the player page's 5,370.
        verified_players: [
          linked(MAIN, { trophies: 5360 }),
          linked(ALT, { name: "Lens Alt", rank: 2000 }),
        ],
      },
    ];
  if (path === "/v1/account/groups")
    return [
      200,
      {
        calendar: CALENDAR,
        limits: DOMAIN.groups,
        season: SEASON_ID,
        groups: python.groups,
      },
    ];
  if (path === `/v1/account/groups/${CLAN_MATES}/comparison`) return [200, comparison()];
  if (path === `/v1/players/${MAIN}/seasons`)
    return [
      200,
      {
        seasons: [
          {
            official_season_id: String(ANCHOR / 1000 - 28 * 86_400),
            season_start: iso(ANCHOR - 28 * DAY),
            season_end: iso(ANCHOR),
            last_day_start: iso(ANCHOR - DAY),
            day_count: 28,
            coverage_state: "partial",
            days_observed: 0,
            days_missing: 28,
            source: "official_league_history",
            official_history: {
              source: "official_league_history",
              observed_at: iso(ANCHOR),
              eod_trophies: 5288,
              final_placement: 412,
            },
          },
        ],
      },
    ];
  if (path === `/v1/players/${MAIN}/today`) return [200, TODAY];
  if (path === `/v1/players/${MAIN}/armies`)
    return [
      200,
      armies(url.searchParams.get("lens")!, Number(url.searchParams.get("days"))),
    ];
  const page = python.pages[path.replace("/v1/players/", "")];
  if (path.startsWith("/v1/players/") && page) {
    const result = structuredClone(page) as ReturnType<typeof mainPage>;
    if (path.endsWith(TUNDRA))
      result.screen_ready.rival_season = {
        reset_rank: 310,
        hit_rate: 1,
        offense: 320,
        defense: -192,
        net_per_day: 128,
        finished_days: 8,
      };
    const goalRank = url.searchParams.get("goal_rank");
    if (goalRank) {
      const goals = cases.filter((c) => c.rule === "goal_plan");
      const goalCase =
        goals[
          result.screen_ready.season.current_day_number === 1
            ? 0
            : python.mainBoard[8]?.[1] === 5444
              ? 5
              : 3
        ];
      const raw = structuredClone(goalCase.args[0]) as {
        history: (number | null)[];
        rank: number;
      };
      raw.rank = Number(goalRank);
      raw.history = [
        5044,
        5114,
        5114,
        5122,
        5186,
        5188,
        null,
        python.mainBoard[8]?.[1] ?? 5324,
      ];
      Object.assign(result.screen_ready, {
        dashboard_goal: { ...raw, plan: goalCase.expected },
      });
    }
    if (url.searchParams.get("battles") === "false") {
      for (const key of [
        "dashboard_season",
        "dashboard_windows",
        "dashboard_goal",
        "battle_statistics",
        "trophy_trends",
      ])
        delete (result.screen_ready as Record<string, unknown>)[key];
      for (const day of result.screen_ready.days) {
        day.offense_events = [];
        day.defense_events = [];
        for (const key of [
          "presentation",
          "display_start",
          "display_start_by_reference",
          "display_end",
        ])
          delete (day as Record<string, unknown>)[key];
      }
    }
    return [200, result];
  }
  if (path === "/v1/leaderboards/live" || path === "/v1/leaderboards/frozen") {
    const board = leaderboard(url.searchParams);
    if (url.searchParams.get("focus_tag") === MAIN && python.liveMoves.length > 1)
      python.liveMoves.shift();
    return [200, board];
  }
  return [404, { error: "not_found" }];
}

const ALL_CARDS = Object.keys(CARDS) as CardId[];

const loaderArgs = (url: string) =>
  ({ request: new Request(url), params: {}, context: {} }) as unknown as Parameters<
    typeof loader
  >[0];

/** Each card's data once its read finishes: the page answers before its cards. */
async function settled(reads: CardReads): Promise<CardDataSet> {
  return Object.fromEntries(
    await Promise.all(
      Object.entries(reads).map(async ([card, read]) => [card, await read]),
    ),
  ) as CardDataSet;
}

async function load() {
  const result = (await loader(loaderArgs(`${ORIGIN}/dashboard`))) as unknown as {
    data: DashboardLoaderData;
  };
  if (result.data.kind !== "signed-in") throw new Error("expected signed in");
  return { ...result.data, cards: await settled(result.data.cards) };
}

describe("dashboard cards, from Python's replies through the reads to the page", () => {
  function defaultsWith(layout: CardId[]) {
    return {
      layout,
      goal: 200,
      cutoffs: [10, 50, 100, 200, 500, 1000, 5000],
      group: null,
      groupWindow: "7" as const,
      basesMode: "held" as const,
    };
  }

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"], now: NOW });
    vi.stubEnv("CLASHLENS_DASHBOARD_ENABLED", "true");
    vi.stubEnv("CLASHLENS_PYTHON_API_URL", "http://python-fixture.test/");
    vi.stubEnv("CLASHLENS_PYTHON_HMAC_SECRET_B64", TEST_SECRET);
    vi.stubEnv("CLASHLENS_PYTHON_HMAC_SECRET_FILE", "");
    mocks.getWebsiteConfig.mockReturnValue(loginConfig(ORIGIN));
    mocks.readLoginIdentity.mockResolvedValue(IDENTITY);
    Object.assign(python, {
      preferences: { dashboard: serializeSettings(defaultsWith(ALL_CARDS)) },
      pages: { [MAIN]: mainPage(), [TUNDRA]: tundraPage() },
      groups: GROUPS,
      liveRank: 316,
      mainBoard: MAIN_BOARD,
      liveMoves: [],
      down: [],
      requests: [],
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: URL | string) => {
        const [status, body] = answer(new URL(String(input)));
        return new Response(JSON.stringify(body), {
          status,
          headers: { "content-type": "application/json" },
        });
      }),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("reads each player page once and asks the boards for the right days", async () => {
    const data = await load();
    const frozen = (offset: number, day: number, limit = 1) => ({
      path: "/v1/leaderboards/frozen",
      query: {
        limit: String(limit),
        offset: String(offset),
        official_season_id: SEASON_ID,
        season_day_number: String(day),
      },
    });
    expect(
      python.requests.filter(({ path }) => path === `/v1/players/${MAIN}`),
    ).toHaveLength(1);
    expect(python.requests).toContainEqual({
      path: "/v1/leaderboards/live",
      query: { limit: "7", offset: "0", focus_tag: MAIN },
    });
    expect(python.requests).toContainEqual(frozen(199, 8));
    expect(python.requests).toContainEqual({
      path: `/v1/players/${MAIN}`,
      query: { dashboard: "true", goal_rank: "200" },
    });
    expect(python.requests).toContainEqual({
      path: "/v1/leaderboards/live",
      query: { limit: "1", offset: "4999" },
    });
    // Rivals at the last Reset: the two pages of 10 holding #315–#321.
    expect(python.requests).toContainEqual(frozen(310, 8, 10));
    expect(python.requests).toContainEqual(frozen(320, 8, 10));
    expect(data.cards["rivals-watch"]?.season?.rows.map((row) => row.rank)).toEqual([
      315, 316, 317, 318, 319, 320, 321,
    ]);
    // Season averages a day for you: 37 of 48 attacks tripled, and trophies
    // over the 6 days with battles, leaving out Day 3's shield day.
    expect(data.cards["rivals-watch"]?.season?.rows[3]).toMatchObject({
      tag: MAIN,
      you: true,
      hitRate: 37 / 48,
      offense: 1810 / 6,
      defense: -1536 / 6,
    });
    expect(data.cards.cutoffs?.reset).toEqual({
      lines: [
        { top: 10, trophies: 6050 },
        { top: 50, trophies: 5780 },
        { top: 100, trophies: 5630 },
        { top: 200, trophies: 5400 },
        { top: 500, trophies: 5230 },
        { top: 1000, trophies: 5090 },
        { top: 5000, trophies: 5005 },
      ],
      you: 5324,
    });
    expect(python.requests).toContainEqual({
      path: `/v1/account/groups/${CLAN_MATES}/comparison`,
      query: { days: "7" },
    });
  });

  it("keeps 7 live rivals for the first and last places on the board", async () => {
    python.liveRank = 1;
    const top = await load();
    expect(top.cards["rivals-watch"]?.live?.rows.map((row) => row.rank)).toEqual([
      1, 2, 3, 4, 5, 6, 7,
    ]);
    python.liveRank = BOARD_SIZE;
    const bottom = await load();
    expect(bottom.cards["rivals-watch"]?.live?.rows.map((row) => row.rank)).toEqual([
      8994, 8995, 8996, 8997, 8998, 8999, 9000,
    ]);
    expect(bottom.cards["rivals-watch"]?.live?.rows[6]?.you).toBe(true);
  });

  it("takes all 7 live rivals at the top from your own read", async () => {
    python.liveRank = 1;
    // After your read you drop to 6th and the 4th player goes top.
    python.liveMoves = [{}, { 1: rankTag(4), 4: rankTag(5), 5: rankTag(6), 6: MAIN }];
    const data = await load();
    expect(
      data.cards["rivals-watch"]?.live?.rows.map((row) => [row.rank, row.tag]),
    ).toEqual([[1, MAIN], ...[2, 3, 4, 5, 6, 7].map((rank) => [rank, rankTag(rank)])]);
  });

  it("uses a second live read at the bottom only when it alone holds all 7", async () => {
    python.liveRank = BOARD_SIZE;
    const rows = async () =>
      (await load()).cards["rivals-watch"]?.live?.rows.map((row) => [row.rank, row.tag]);
    // Two players swap after your read; the second read still holds all 7.
    python.liveMoves = [{}, { 8996: rankTag(8997), 8997: rankTag(8996) }];
    expect(await rows()).toEqual([
      [8994, rankTag(8994)],
      [8995, rankTag(8995)],
      [8996, rankTag(8997)],
      [8997, rankTag(8996)],
      [8998, rankTag(8998)],
      [8999, rankTag(8999)],
      [9000, MAIN],
    ]);
    // You swap with the player it centres on; it holds 6 of your rows, so
    // your own read's 6 stay.
    python.liveMoves = [{}, { 8998: MAIN, 9000: rankTag(8998) }];
    expect(await rows()).toEqual([
      ...[8995, 8996, 8997, 8998, 8999].map((rank) => [rank, rankTag(rank)]),
      [9000, MAIN],
    ]);
  });

  const day6 = (data: Awaited<ReturnType<typeof load>>) =>
    data.cards["heat-map"]?.days.find((day) => day.day === 6);
  const week = (data: Awaited<ReturnType<typeof load>>) =>
    data.cards["offense-consistency"]?.windows["7"];

  it("leaves a day not available when Python leaves its result unknown", async () => {
    // Day 6: six triples recorded, eight defenses for -320, and a gap in the battle log.
    python.pages[MAIN] = mainPage({ triples: 6, held: 0, attacks: 6, gap: true }, 9);
    const data = await load();
    expect(day6(data)).toMatchObject({ net: null, endTrophies: null, hits: null });
    expect(data.cards["recent-form"]?.windows["7"]?.form).toMatchObject({
      window: { first: 2, last: 8 },
      counted: 5,
      total: 228,
    });
    // Day 6's attacks may be missing, so its slots are not counted as misses.
    expect(week(data)?.consistency).toMatchObject({
      attacks: 32,
      slots: 40,
      triples: 26,
    });
    expect(
      week(data)?.consistency?.perDay.find((day) => day.day === 6)?.triples,
    ).toBeNull();
  });

  it("keeps a day's attacks when only its defenses may be missing", async () => {
    // Day 6: all 8 attacks recorded, 6 defenses, and a gap in the battle log.
    python.pages[MAIN] = mainPage({ defenses: 6, gap: true }, 10);
    const data = await load();
    expect(day6(data)).toMatchObject({ net: null, triples: 5, offense: 290 });
    expect(day6(data)?.hits).toHaveLength(8);
    expect(week(data)?.consistency).toMatchObject({
      attacks: 40,
      slots: 48,
      triples: 31,
    });
    expect(week(data)?.consistency?.perDay.find((day) => day.day === 6)?.triples).toBe(5);
  });

  it("leaves a day's attacks unknown when more than 8 are recorded", async () => {
    // Day 6: nine recorded triples in an unbroken battle log.
    python.pages[MAIN] = mainPage({ attacks: 9, triples: 9 }, 12);
    const data = await load();
    expect(day6(data)?.hits).toBeNull();
    expect(week(data)?.consistency).toMatchObject({ slots: 40, triples: 26 });
    expect(
      week(data)?.consistency?.perDay.find((day) => day.day === 6)?.triples,
    ).toBeNull();
  });

  it("leaves your own Group watch row out when your numbers could not be read", async () => {
    python.preferences = {
      dashboard: serializeSettings({
        ...defaultsWith(["group-watch"]),
        group: ALPHA,
        groupWindow: "season",
      }),
    };
    python.pages = { [TUNDRA]: tundraPage() };
    const rows = (await load()).cards["group-watch"]?.rows ?? [];
    expect(rows.some((row) => row.you)).toBe(false);
    python.groups = [{ ...GROUPS[0]!, tags: [] }];
    const empty = (await load()).cards["group-watch"]?.rows ?? [];
    expect(empty.some((row) => row.you)).toBe(false);
  });

  it("reads today once for Legend day and Bases you attacked, and each army card at 7 days", async () => {
    const data = await load();
    // Both cards are as old as the board behind the range and the comparisons.
    expect(data.cards["legend-day"]?.rangeAtMs).toBe(NOW - 15 * 60_000);
    expect(data.cards.bases?.comparedAtMs).toBe(NOW - 15 * 60_000);
    expect(data.cards["legend-day"]).toMatchObject({
      range: { best: 95, worst: 760 },
      projected: 240,
    });
    expect(data.cards.bases?.rows?.map((row) => row.name).sort()).toEqual(["Ava", "Bo"]);
    const reads = python.requests.filter(({ path }) =>
      path.startsWith(`/v1/players/${MAIN}/`),
    );
    expect(reads.filter(({ path }) => path.endsWith("/today"))).toHaveLength(1);
    expect(
      reads.filter(({ path }) => path.endsWith("/armies")).map(({ query }) => query),
    ).toEqual(
      expect.arrayContaining([
        { lens: "defense", days: "7" },
        { lens: "offense", days: "7" },
      ]),
    );
  });

  it("keeps Legend day from the player page when today's read fails", async () => {
    python.down = ["/today", "/armies"];
    const data = await load();
    expect(data.cards["legend-day"]?.day).not.toBeNull();
    expect(data.cards["legend-day"]?.range).toBeNull();
    for (const card of ["bases", "armies-defense", "armies-offense"] as const)
      expect(data.cards[card]).toBeNull();
  });

  it("follows the saved Goal, Cutoffs lines and group for the whole Season", async () => {
    python.preferences = {
      dashboard: serializeSettings({
        layout: ["goal", "cutoffs", "group-watch"],
        goal: 50,
        cutoffs: [10, 20, 50, 100, 200, 300, 400],
        group: ALPHA,
        groupWindow: "season",
        basesMode: "held",
      }),
    };
    const data = await load();
    expect(Object.keys(data.cards)).toEqual(["goal", "cutoffs", "group-watch"]);
    expect(python.requests).toContainEqual({
      path: "/v1/leaderboards/frozen",
      query: {
        limit: "1",
        offset: "49",
        official_season_id: SEASON_ID,
        season_day_number: "8",
      },
    });
    expect(data.cards.cutoffs?.live.lines.map((line) => line.top)).toEqual([
      10, 20, 50, 100, 200, 300, 400,
    ]);
    // Whole Season reads each member's page, plus yours; no 7-day comparison.
    expect(python.requests.some(({ path }) => path.endsWith("/comparison"))).toBe(false);
    const group = data.cards["group-watch"];
    expect(group).toMatchObject({ window: "season", days: 8 });
    expect(
      group?.rows.map((row) => [row.name, row.trophies, Math.round(row.gain!)]),
    ).toEqual([
      ["Tundra", 5375, 128],
      ["Lens Main", 5370, 46],
    ]);
  });

  it("leaves only the card whose reads fail unavailable", async () => {
    python.down = ["/v1/account/groups", "/seasons"];
    const data = await load();
    expect(data.cards["group-watch"]).toBeNull();
    // A missing last-Season finish leaves the graph standing.
    expect(data.cards["season-graph"]).not.toBeNull();
    expect(data.cards["season-graph"]?.lastSeason).toBeNull();
    expect(Math.round(data.cards.goal!.plan!.need)).toBe(44);
  });

  it("keeps a failed read unavailable, not nothing saved", async () => {
    python.down = ["/v1/leaderboards/frozen"];
    const data = await load();
    expect(data.cards.goal).not.toBeNull();
    expect(Math.round(data.cards.goal!.plan!.need)).toBe(44);
    expect(data.cards["rivals-watch"]).toBeNull();
    expect(data.cards["heat-map"]).not.toBeNull();
    python.down = [`/v1/players/${MAIN}`];
    expect((await load()).cards.cutoffs).toBeNull();
  });

  it("places you against saved boards with your trophies on them", async () => {
    // Day 8's board holds you at 5,444, before the automatic defense loss;
    // the day ends 120 lower, at 5,324, after it.
    python.mainBoard = { ...MAIN_BOARD, 8: [318, 5444] };
    const data = await load();
    expect(data.cards.cutoffs?.reset?.you).toBe(5444);
    expect(data.cards.goal).toMatchObject({
      you: 5324,
      youThen: 5044,
      history: [5044, 5114, 5114, 5122, 5186, 5188, null, 5444],
      plan: { gap: 44, pace: 40, status: "on" },
    });
  });

  it("reads no groups as none to show", async () => {
    python.groups = [];
    expect((await load()).cards["group-watch"]).toMatchObject({
      groups: [],
      groupId: null,
      rows: [],
    });
  });

  it("waits for the first Reset on Day 1", async () => {
    const page = mainPage();
    page.screen_ready.dashboard_windows = { "3": null, "7": null, season: null };
    page.screen_ready.rival_season.finished_days = 0;
    page.screen_ready.season.current_day_number = 1;
    page.screen_ready.dashboard_season = { ...suppliedSeason(11), today: 1, days: [] };
    page.screen_ready.season_day_starts = [];
    page.screen_ready.recent_day_starts = [];
    python.pages[MAIN] = page;
    const data = await load();
    expect(data.cards.goal).toMatchObject({ plan: null, finished: 0 });
    for (const card of [
      "heat-map",
      "season-graph",
      "recent-form",
      "offense-consistency",
    ] as const)
      expect(data.cards[card]).toMatchObject({ today: 1, days: [] });
    expect(
      data.cards.cutoffs?.live.lines.find((line) => line.top === 200)?.trophies,
    ).toBe(5420);
  });

  it("takes your Cutoffs trophies and Season reset from the player page", async () => {
    python.pages[MAIN] = { ...mainPage(), season_reset_pending: true };
    const data = await load();
    expect(data.cards.cutoffs?.live).toMatchObject({
      you: null,
      observedAtMs: NOW - 3 * 60_000,
    });
  });

  it("adds a reset at the closing Reset to a day's end when the next day has no start", async () => {
    const page = mainPage();
    Object.assign(
      page.screen_ready.days.find((day) => day.season_day_number === 8)!,
      {
        adjustments: [{ type: "weekly_reset", amount: 80 }],
      },
    );
    page.screen_ready.dashboard_season = suppliedSeason(5);
    python.pages[MAIN] = page;
    const data = await load();
    // 5,238 at the start, +86 from battles, +80 from the reset.
    expect(
      data.cards["season-graph"]?.days.find((day) => day.day === 8)?.endTrophies,
    ).toBe(5404);
    // Cutoffs' Last Reset keeps your trophies on that day's board.
    expect(data.cards.cutoffs?.reset?.you).toBe(5324);
  });
});

describe("dashboard card numbers", () => {
  it("keeps 3 above and 3 below, filling from the other side at the edges", () => {
    const rows = Array.from({ length: 11 }, (_, index) => index + 1);
    expect(around(rows, 5, 3, 3)).toEqual([3, 4, 5, 6, 7, 8, 9]);
    expect(around(rows, 0, 3, 3)).toEqual([1, 2, 3, 4, 5, 6, 7]);
    expect(around(rows, 10, 3, 3)).toEqual([5, 6, 7, 8, 9, 10, 11]);
    expect(around([1, 2, 3], 1, 3, 3)).toEqual([1, 2, 3]);
  });
});
