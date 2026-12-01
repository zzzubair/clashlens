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

const TAG = "#PC2QRC9QY";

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
