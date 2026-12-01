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
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  createPythonClient: vi.fn(),
  getPlayerLookup: vi.fn(),
  getLiveClan: vi.fn(),
}));

vi.mock("../../app/services/live-clan.server", () => ({
  getLiveClan: mocks.getLiveClan,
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
import {
  clanProfileLink,
  copyArmyLink,
  playerProfileLink,
} from "../../app/lib/game-links";
import { RouterContextProvider } from "react-router";
import { playerPage } from "../fixtures/player-route-data";
import type { PlayerPage } from "../../app/lib/contracts";
import { loader as playerLoader } from "../../app/pages/data/player.server";
import { PythonApiError } from "../../app/services/python-response.server";

const TAG = "#PC2QRC9QY";
const page = (clan: string, clanTag: string | null) =>
  playerPage({
    tag: TAG,
    name: "VANGUARD",
    clan,
    clanTag,
    observedAt: "2026-10-23T12:00:00Z",
  });

describe("in-game links", () => {
  it("opens the player's and the clan's profile by tag, keeping the #", () => {
    expect(playerProfileLink(TAG)).toBe(
      "https://link.clashofclans.com/en?action=OpenPlayerProfile&tag=%23PC2QRC9QY",
    );
    expect(clanProfileLink("#2CLAN")).toBe(
      "https://link.clashofclans.com/en?action=OpenClanProfile&tag=%232CLAN",
    );
    expect(copyArmyLink("u1x2-3")).toBe(
      "https://link.clashofclans.com/en?action=CopyArmy&army=u1x2-3",
    );
  });
});

describe("live clan client boundary", () => {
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
    vi.restoreAllMocks();
    process.env = { ...saved };
  });

  async function readWith(status: number, payload: unknown) {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify(payload), { status }));
    vi.stubGlobal("fetch", fetchMock);
    const { getLiveClan } = await vi.importActual<
      typeof import("../../app/services/live-clan.server")
    >("../../app/services/live-clan.server");
    return { clan: await getLiveClan("203.0.113.9", TAG), fetchMock };
  }

  it("reads the player's clan right now from the private API", async () => {
    const { clan, fetchMock } = await readWith(200, {
      tag: TAG,
      live: true,
      clan: { name: "Titans2.0", tag: "#2CLAN" },
    });
    expect(clan).toEqual({ clan: { name: "Titans2.0", tag: "#2CLAN" } });
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "http://python-fixture.test/v1/players/%23PC2QRC9QY/clan",
    );
  });

  it("reads a player in no clan", async () => {
    const { clan } = await readWith(200, { tag: TAG, live: true, clan: null });
    expect(clan).toEqual({ clan: null });
  });

  it.each([
    [200, { tag: TAG, live: false, reason: "cap" }, ["cap"]],
    [200, { tag: TAG, live: false, reason: "timeout" }, ["timeout"]],
    [200, { tag: TAG, live: false }, ["unusable_answer"]],
    [200, { tag: "#2PP", live: true, clan: null }, ["unusable_answer"]],
    [
      200,
      { tag: TAG, live: true, clan: { name: "Titans2.0", tag: "2CLAN" } },
      ["unusable_answer"],
    ],
    [503, { error: "unavailable" }, ["api_error"]],
  ])("keeps the saved clan for HTTP %i %j", async (status, payload, reasons) => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { clan } = await readWith(status, payload);
    expect(clan).toBeNull();
    expect(loggedReasons(warn)).toEqual(reasons);
  });

  it("keeps the saved clan and logs why when the private API is too slow", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new DOMException("too slow", "TimeoutError")),
    );
    const { getLiveClan } = await vi.importActual<
      typeof import("../../app/services/live-clan.server")
    >("../../app/services/live-clan.server");
    expect(await getLiveClan("203.0.113.9", TAG)).toBeNull();
    expect(loggedReasons(warn)).toEqual(["website_timeout"]);
  });

  function loggedReasons(warn: { mock: { calls: unknown[][] } }) {
    return warn.mock.calls.map(([line]) => JSON.parse(String(line)).reason);
  }

  it("asks nothing for a visitor with no known address", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { getLiveClan } = await vi.importActual<
      typeof import("../../app/services/live-clan.server")
    >("../../app/services/live-clan.server");
    expect(await getLiveClan(undefined, TAG)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("the player page loader's live reads", () => {
  beforeEach(() => {
    vi.stubEnv("CLASHLENS_CREWS_ENABLED", "");
    mocks.getPlayerLookup.mockReset().mockResolvedValue({ tag: TAG, state: "tracking" });
    mocks.getLiveClan.mockReset().mockResolvedValue(null);
  });

  const tracked = (player: PlayerPage, more: Record<string, unknown> = {}) =>
    mocks.createPythonClient.mockReset().mockReturnValue({
      getPlayer: vi.fn().mockResolvedValue(player),
      getPlayerSeasons: vi.fn().mockResolvedValue([]),
      ...more,
    });

  async function load({ tag = TAG, address }: { tag?: string; address?: string } = {}) {
    const context = new RouterContextProvider();
    // Other cases here reset the module registry, so read the context key the loader will.
    const { clientAddressContext } =
      await import("../../app/server/client-address.server");
    context.set(clientAddressContext, address);
    return playerLoader({
      request: new Request(
        `https://clashlens.example/players/${encodeURIComponent(tag)}`,
      ),
      params: { tag },
      context,
    } as never);
  }

  it("asks the game for this player's live clan as the visitor", async () => {
    tracked(page("Titans2.0", null));
    mocks.getLiveClan.mockResolvedValue({ clan: { name: "Titans3.0", tag: "#2CLAN" } });
    const data = await load({ address: "203.0.113.9" });
    expect(data.player?.profile.clan).toBe("Titans2.0");
    expect(await data.liveClan).toEqual({ clan: { name: "Titans3.0", tag: "#2CLAN" } });
    expect(mocks.getLiveClan).toHaveBeenCalledWith("203.0.113.9", TAG);
  });

  it.each([
    [
      "says the player is in none",
      () => mocks.getLiveClan.mockResolvedValue({ clan: null }),
      { clan: null },
    ],
    ["gives no answer", () => mocks.getLiveClan.mockResolvedValue(null), null],
    ["read fails", () => mocks.getLiveClan.mockRejectedValue(new Error("down")), null],
  ])("keeps the saved clan beside a live read that %s", async (_case, answer, live) => {
    tracked(page("Titans2.0", "#2CLAN"));
    answer();
    const data = await load();
    expect(data.player?.profile.clan).toBe("Titans2.0");
    expect(data.player?.profile.clanTag).toBe("#2CLAN");
    expect(await data.liveClan).toEqual(live);
  });

  it("reads the live clan for a player known only from their newest profile", async () => {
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
    mocks.getLiveClan.mockResolvedValue({ clan: { name: "Titans2.0", tag: "#2CLAN" } });
    const data = await load();
    expect(data.player).toBeNull();
    expect(data.lookup?.profile?.clan_tag).toBe("#2CLAN");
    expect(await data.liveClan).toEqual({ clan: { name: "Titans2.0", tag: "#2CLAN" } });
  });

  it("asks the game for one visitor's live clans six times a minute, then keeps the saved clan", async () => {
    vi.stubEnv("CLASHLENS_PYTHON_API_URL", "http://python-fixture.test/");
    vi.stubEnv(
      "CLASHLENS_PYTHON_HMAC_SECRET_B64",
      "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
    );
    (await import("../../app/server/abuse.server")).clearPublicRefreshLimits();
    const { getLiveClan } = await vi.importActual<
      typeof import("../../app/services/live-clan.server")
    >("../../app/services/live-clan.server");
    mocks.getLiveClan.mockImplementation(getLiveClan);
    const clanReads = vi.fn((input: string | URL | Request) => {
      const tag = decodeURIComponent(String(input).split("/players/")[1].split("/")[0]);
      const clan = { name: "Titans3.0", tag: "#2CLAN" };
      return Promise.resolve(Response.json({ tag, live: true, clan }));
    });
    vi.stubGlobal("fetch", clanReads);
    tracked(page("Titans2.0", "#2CLAN"));
    const live = { clan: { name: "Titans3.0", tag: "#2CLAN" } };
    try {
      const tags = ["#2PP", "#8PY", "#9PY", "#2QQ", "#2LL", "#2GG", "#2RR"];
      const clans = [];
      for (const tag of tags) {
        clans.push(await (await load({ tag, address: "203.0.113.9" })).liveClan);
      }
      expect(clanReads).toHaveBeenCalledTimes(6);
      expect(clans.slice(0, 6)).toEqual(Array(6).fill(live));
      expect(clans[6]).toBeNull();

      const other = await (await load({ address: "203.0.113.10" })).liveClan;
      expect(clanReads).toHaveBeenCalledTimes(7);
      expect(other).toEqual(live);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("reads the player's live rank and Reset place, or nothing when the board can't say", async () => {
    const board = (resetRank: number | null) => ({
      entries: [
        { rank: 129, tag: "#2PP", resetRank: 140 },
        { rank: 130, tag: TAG, resetRank },
      ],
    });
    const getTrackedLeaderboard = vi.fn().mockResolvedValue(board(150));
    tracked(page("Titans2.0", "#2CLAN"), { getTrackedLeaderboard });
    expect(await (await load()).liveRank).toEqual({ now: 130, atReset: 150 });
    expect(getTrackedLeaderboard).toHaveBeenCalledWith(1, "live", 0, undefined, TAG);

    getTrackedLeaderboard.mockResolvedValue(board(null));
    expect(await (await load()).liveRank).toEqual({ now: 130, atReset: null });

    getTrackedLeaderboard.mockResolvedValue({
      entries: [{ rank: 1, tag: "#2PP", resetRank: 1 }],
    });
    expect(await (await load()).liveRank).toBeNull();

    getTrackedLeaderboard.mockRejectedValue(
      new PythonApiError(404, { error: "missing" }),
    );
    const missing = await load();
    expect(missing.player?.profile.name).toBe("VANGUARD");
    expect(await missing.liveRank).toBeNull();
  });
});
