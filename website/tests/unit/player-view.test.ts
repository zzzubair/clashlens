import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ requestJson: vi.fn() }));

vi.mock("../../app/services/python-transport.server", () => ({
  requestJson: mocks.requestJson,
}));

import { loader } from "../../app/routes/player";
import { readPlayerView } from "../../app/services/player-view.server";
import { getPlayer } from "../../app/services/players.server";
import { PythonApiError } from "../../app/services/python-response.server";
import { CALENDAR, RAW_PLAYER_FACTS } from "../fixtures/player-route-data";

const TAG = "#2PP";
const PATH = "/v1/players/%232PP";
const ANSWERS: Record<string, unknown> = {
  "/lookup": { tag: TAG, state: "checking" },
  "/seasons": { tag: TAG, seasons: [] },
  "/past-seasons": {
    tag: TAG,
    fetched_at: null,
    seasons: [
      {
        season_id: "2024-07",
        season_start: null,
        season_end: null,
        trophies: 5011,
        global_rank: 934651,
      },
    ],
  },
};
const VIEW = {
  kind: "player-view",
  tag: TAG,
  player: null,
  lookup: ANSWERS["/lookup"],
  seasons: ANSWERS["/seasons"],
  past_seasons: ANSWERS["/past-seasons"],
};

const PLAYER = {
  tag: TAG,
  name: "Nova",
  trophies: 6000,
  screen_ready: {
    ...RAW_PLAYER_FACTS,
    days: [],
    current_day_start: null,
    recent_day_starts: [],
    season_day_starts: [],
    history_day_starts: [],
    history_day_numbers: {},
    season: null,
    data_quality: [],
    provenance: {
      source: "test",
      observed_at: CALENDAR.as_of,
      freshness: "fresh",
      confidence: "high",
      coverage: "complete",
      version: "test",
    },
  },
};

async function settled() {
  const view = readPlayerView(TAG);
  const parts = await Promise.allSettled([
    view.player(),
    view.lookup(),
    view.seasons(),
    view.pastSeasons(),
  ]);
  return parts.map((part) =>
    part.status === "fulfilled"
      ? part.value
      : [(part.reason as PythonApiError).status, (part.reason as PythonApiError).payload],
  );
}

describe("the player page's one read", () => {
  beforeEach(() => {
    mocks.requestJson.mockReset().mockImplementation(async (target: string) => {
      const part = target.slice(PATH.length);
      if (part === "/view") return VIEW;
      if (part in ANSWERS) return ANSWERS[part];
      throw new PythonApiError(404, { error: "player_not_found" });
    });
  });

  it("loads a named player and past Seasons with a single player request", async () => {
    mocks.requestJson.mockResolvedValue({ ...VIEW, player: PLAYER });
    const data = await loader({
      request: new Request("http://localhost/players/%232PP"),
      params: { tag: TAG },
    } as never);
    expect(data.player?.profile.name).toBe("Nova");
    expect(data.lookup?.state).toBe("checking");
    expect(data.seasons).toEqual([]);
    expect(await data.pastSeasons).toMatchObject([
      { seasonId: "2024-07", trophies: 5011 },
    ]);
    const targets = mocks.requestJson.mock.calls.map(([target]) => target);
    expect(targets.filter((path) => path !== `${PATH}/crews`)).toEqual([`${PATH}/view`]);
  });

  it("asks once and shows what the separate reads show", async () => {
    const once = await settled();
    expect(mocks.requestJson).toHaveBeenCalledExactlyOnceWith(`${PATH}/view`, {
      method: "GET",
    });
    expect(once[0]).toEqual([404, { error: "player_not_found" }]);

    const separate = mocks.requestJson.getMockImplementation()!;
    mocks.requestJson.mockImplementation(async (target: string) => {
      if (target.endsWith("/view")) throw new PythonApiError(404, {});
      return separate(target);
    });
    expect(await settled()).toEqual(once);
    expect(mocks.requestJson).toHaveBeenCalledTimes(6);
  });

  it("shows a tracked player and hides past Seasons left out of the answer", async () => {
    mocks.requestJson.mockResolvedValue({ ...VIEW, player: PLAYER, past_seasons: null });
    const [player, lookup, , pastSeasons] = await settled();
    expect(player).toMatchObject({ kind: "player-page", tag: TAG });
    expect(lookup).toEqual(ANSWERS["/lookup"]);
    expect(pastSeasons).toEqual([404, { error: "player_not_found" }]);
    mocks.requestJson.mockResolvedValue(PLAYER);
    expect(player).toEqual(await getPlayer(TAG));
  });

  it.each(["timeout", "busy"])("does not multiply requests on %s", async (error) => {
    mocks.requestJson.mockRejectedValue(new PythonApiError(503, { error }));
    expect(await settled()).toEqual(Array(4).fill([503, { error }]));
    expect(mocks.requestJson).toHaveBeenCalledTimes(1);
  });

  it("rejects a view for another tag without requesting the parts again", async () => {
    mocks.requestJson.mockResolvedValue({ ...VIEW, tag: "#8PY" });
    expect(await settled()).toEqual(Array(4).fill([502, { error: "malformed" }]));
    expect(mocks.requestJson).toHaveBeenCalledTimes(1);
  });
});
