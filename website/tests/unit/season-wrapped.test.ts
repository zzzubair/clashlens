import { PassThrough } from "node:stream";
import { createElement, type ReactElement } from "react";
import { renderToPipeableStream, renderToStaticMarkup } from "react-dom/server";
import {
  MemoryRouter,
  createStaticHandler,
  createStaticRouter,
  StaticRouterProvider,
} from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ requestJson: vi.fn() }));

vi.mock("../../app/services/python-transport.server", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../app/services/python-transport.server")>();
  return { ...actual, requestJson: mocks.requestJson };
});
vi.mock("../../app/server/public-origin.server", () => ({
  getPublicOrigin: async () => "https://clashlens.example",
}));

import { labelPlaces } from "../../app/components/WrappedCharts";
import { WrappedLink } from "../../app/components/WrappedLink";
import type { SummarizedSeasonRef } from "../../app/lib/contracts";
import {
  localHours,
  percent,
  seasonMonth,
  storyArc,
  storySlides,
  wrappedEntry,
  wrappedPath,
} from "../../app/lib/wrapped";
import { posterDescription, posterFacts } from "../../app/lib/wrapped-poster";
import PlayerWrappedRoute, {
  loader,
  meta,
  type WrappedLoaderData,
} from "../../app/routes/player-wrapped";
import { PythonApiError } from "../../app/services/python-response.server";
import { mapWrapped } from "../../app/services/wrapped.server";
import { wrappedPayload } from "../fixtures/season-wrapped";

const TAG = "#2PP";
const SEASON = "1783918800";
const ENDED = Date.parse("2026-08-10T05:00:00Z");

function seasonRef(overrides: Partial<SummarizedSeasonRef> = {}): SummarizedSeasonRef {
  return {
    seasonId: SEASON,
    seasonStart: "2026-07-13T05:00:00+00:00",
    seasonEnd: "2026-08-10T05:00:00+00:00",
    lastDayStart: "2026-08-09T05:00:00+00:00",
    dayCount: 28,
    coverageState: "partial",
    daysObserved: 27,
    daysMissing: 1,
    source: "tracked_summary",
    officialHistory: {
      observedAt: "2026-08-10T12:00:00Z",
      eodTrophies: 8893,
      finalPlacement: 1234,
    },
    ...overrides,
  };
}

const waitingRef = (overrides: Partial<SummarizedSeasonRef> = {}) =>
  seasonRef({
    officialHistory: {
      observedAt: "2026-08-10T12:00:00Z",
      eodTrophies: 8893,
      finalPlacement: null,
    },
    ...overrides,
  });

function waitingPayload() {
  const payload = wrappedPayload() as Record<string, unknown>;
  return {
    kind: payload.kind,
    tag: payload.tag,
    name: payload.name,
    clan: payload.clan,
    seasons: [],
    waiting: payload.seasons,
    season: null,
  };
}

function load(url = `https://clashlens.example/players/%232PP/wrapped`) {
  return loader({ request: new Request(url), params: { tag: TAG } } as never);
}

async function renderRoute(data: WrappedLoaderData, search = ""): Promise<string> {
  const handler = createStaticHandler([
    { path: "/players/:tag/wrapped", Component: PlayerWrappedRoute, loader: () => data },
  ]);
  const context = await handler.query(
    new Request(`https://clashlens.example/players/%232PP/wrapped${search}`),
  );
  if (context instanceof Response) throw new Error("unexpected route response");
  const router = createStaticRouter(handler.dataRoutes, context);
  const html = await renderAll(createElement(StaticRouterProvider, { router, context }));
  return html.replaceAll("<!-- -->", "");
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

const link = (
  seasons: SummarizedSeasonRef[],
  selectedSeason: string | null,
  nowMs: number,
) =>
  renderToStaticMarkup(
    createElement(
      MemoryRouter,
      null,
      createElement(WrappedLink, { tag: TAG, seasons, selectedSeason, nowMs }),
    ),
  );

beforeEach(() => {
  mocks.requestJson.mockReset();
  vi.stubEnv("CLASHLENS_NEW_LOOK", "true");
  vi.stubEnv("CLASHLENS_SEASON_WRAPPED_ENABLED", "true");
});

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("the switch that keeps Wrapped closed until its owner opens it", () => {
  it("answers 404 without asking for a story unless Wrapped and the new look are both on", async () => {
    mocks.requestJson.mockResolvedValue(wrappedPayload());
    for (const [look, open] of [
      ["true", ""],
      ["true", "1"],
      ["", "true"],
    ]) {
      vi.stubEnv("CLASHLENS_NEW_LOOK", look);
      vi.stubEnv("CLASHLENS_SEASON_WRAPPED_ENABLED", open);
      await expect(load()).rejects.toMatchObject({ init: { status: 404 } });
    }
    expect(mocks.requestJson).not.toHaveBeenCalled();
  });
});

describe("reading the Python answer", () => {
  it("keeps every card's numbers from the real answer", () => {
    const wrapped = mapWrapped(wrappedPayload(), TAG);
    const story = wrapped.story!;
    expect(wrapped.seasons.map((season) => season.seasonId)).toEqual([SEASON]);
    expect(story.season.officialFinalRank).toBe(1234);
    expect(story.season.trackedFinalRank).toBe(4);
    expect(story.season.finalTrophies).toBe(8893);
    expect(story.season.days).toHaveLength(28);
    expect(story.season.days[8]?.state).toBe("unplayed");
    expect(story.season.days[11]?.state).toBe("missing");
    expect(story.season.attackStars).toEqual([3, 5, 44, 142]);
    expect(story.league.finalTrophies?.beatsPercent).toBe(90);
    expect(localHours(story.detail!.attackTimes, "UTC")[21]).toBe(72);
    expect(story.armies?.offense[0]?.variant?.name).toBe("Revenge Thrower");
    expect(story.persona.name).toBe("Brick Wall");
  });

  it("rejects an answer that would draw wrong cards", () => {
    type Payload = {
      kind: unknown;
      tag: unknown;
      season: { official_final_rank: unknown; days: unknown[] };
      league: { offense: { beats_percent: unknown } };
      detail: { attack_times: unknown };
    };
    const broken = [
      (payload: Payload) => (payload.kind = "player"),
      (payload: Payload) => (payload.tag = "#9PP"),
      (payload: Payload) => (payload.season.official_final_rank = null),
      (payload: Payload) => payload.season.days.pop(),
      (payload: Payload) => (payload.league.offense.beats_percent = 101),
      (payload: Payload) => (payload.detail.attack_times = [1, 2]),
    ];
    for (const breakIt of broken) {
      const payload = wrappedPayload() as unknown as Payload;
      breakIt(payload);
      expect(() => mapWrapped(payload, TAG)).toThrow(PythonApiError);
    }
  });

  it("reads a Season still waiting for its official final rank as no story", () => {
    const wrapped = mapWrapped(waitingPayload(), TAG);
    expect(wrapped.story).toBeNull();
    expect(wrapped.seasons).toEqual([]);
    expect(wrapped.waiting.map((season) => season.seasonId)).toEqual([SEASON]);
  });
});

describe("which Seasons Wrapped covers", () => {
  it("needs a tracked, ended Season with the official final rank saved", () => {
    const after = ENDED + 3_600_000;
    expect(wrappedEntry([seasonRef()], after)?.seasonId).toBe(SEASON);
    expect(wrappedEntry([waitingRef()], after)).toBeNull();
    expect(wrappedEntry([seasonRef({ officialHistory: null })], after)).toBeNull();
    expect(wrappedEntry([seasonRef()], ENDED - 1)).toBeNull();
    expect(
      wrappedEntry([seasonRef({ source: "official_league_history" })], after),
    ).toBeNull();
    const older = seasonRef({
      seasonId: "1781499600",
      seasonStart: "2026-06-15T05:00:00+00:00",
      seasonEnd: "2026-07-13T05:00:00+00:00",
    });
    expect(wrappedEntry([older, seasonRef()], after)?.seasonId).toBe(SEASON);
    expect(wrappedEntry([older, waitingRef()], after)?.seasonId).toBe("1781499600");
  });

  it("shows the entry link only once the official final rank is saved", () => {
    const after = ENDED + 86_400_000;
    const shown = link([seasonRef()], null, after);
    expect(shown).toContain(`href="${wrappedPath(TAG, SEASON).replace("&", "&amp;")}"`);
    expect(shown).toContain("Season Wrapped");
    expect(link([waitingRef()], null, after)).toBe("");
    expect(link([waitingRef()], SEASON, after)).toBe("");
    expect(link([seasonRef()], SEASON, ENDED + 60 * 86_400_000)).toContain(
      "Season Wrapped",
    );
    expect(link([seasonRef()], null, ENDED + 29 * 86_400_000)).toBe("");
  });
});

describe("the Wrapped page", () => {
  it("opens a full-screen story with a bar for every slide", async () => {
    mocks.requestJson.mockResolvedValue(wrappedPayload());
    const data = await load();
    expect(mocks.requestJson).toHaveBeenCalledWith("/v1/players/%232PP/wrapped", {
      method: "GET",
    });
    const html = await renderRoute(data);
    expect(html).toContain('class="wr-deck look-a"');
    expect(html).toContain("Your July Season");
    expect(html).toMatch(/<button[^>]*>Start<\/button>/);
    expect(html).toContain("26 recorded Legend days. 388 recorded battles.");
    expect(
      [...html.matchAll(/aria-label="Slide (\d+) of 8: ([^"]+)"/g)].map((m) => m[2]),
    ).toEqual([
      "Your Season",
      "Your Season&#x27;s arc",
      "Where you landed",
      "On the attack",
      "Holding the line",
      "Signature army",
      "Your danger hour",
      "Your Legend Persona",
    ]);
    expect(html).toContain(
      `href="/players/%232PP/wrapped?season=${SEASON}&amp;view=all"`,
    );
    expect(html).toContain('aria-label="Close Season Wrapped"');
    expect(html).not.toMatch(/<audio|\.mp3|music/i);
    expect(html).not.toContain("Not published yet");
  });

  it("shows every slide's numbers on the All numbers view", async () => {
    mocks.requestJson.mockResolvedValue(wrappedPayload());
    const html = await renderRoute(await load(), `?season=${SEASON}&view=all`);
    expect(html).not.toContain("wr-deck");
    for (const text of [
      "#1,234",
      "official final rank",
      "8,893 trophies · Higher than 90% of players",
      "Your highest recorded place on the Clash Lens board came on Day",
      "Best recorded day +298 (Day 20) · worst recorded −224 (Day 15)",
      "Across 194 recorded attacks, you landed…",
      "142",
      "three-star attacks",
      "Including 1 recorded perfect +320 day!",
      "Best recorded brick-wall day: only 0 lost in 8 defenses on Day 20.",
      "73% of 194 attacks with known stars",
      "194 defenses with known stars · 16.2 trophies lost a recorded defense",
      "your most used army type",
      "50% of 2 attacks with a known army · 100% three stars vs 50% for Thrower in the Top 10,000",
      "Variant used most: Revenge Thrower, 1 of 1 Thrower attack.",
      "Your danger hour",
      "Of 194 attacks with a saved time, 24% came after midnight and 24% in the last 3 hours before Reset.",
      "Brick Wall",
      "You lost 16.2 trophies a recorded defense, fewer than 90% of players.",
      "Copy link",
      "Download image",
      "Play the story",
    ])
      expect(html).toContain(text);
    expect(html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ")).toContain(
      "When it mattered, you reached for… Thrower your most used army type",
    );
    expect(html).not.toContain("Replay story");
    expect(html).not.toContain("no longer kept");
    expect(html).not.toMatch(/tracked (Legends|players)/);
    expect(html).toContain("on Clash Lens&#x27;s last Daily board.");
  });

  it("calls figures recorded only while a day or its battles are missing", async () => {
    const payload = wrappedPayload();
    const words = async (partial: boolean) => {
      payload.season.rhythm.partial = partial;
      mocks.requestJson.mockResolvedValue(payload);
      const data = await load();
      const facts = posterFacts(data.wrapped!, data.wrapped!.story!);
      const html = await renderRoute(data, "?view=all");
      const text = html.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
      return `${text} ${facts.ribbon.join(" · ")} ${posterDescription(facts)}`;
    };
    payload.persona.reason = "Played 26 Legend days this Season.";
    for (const day of payload.season.days) day.reset_rank = 40 - (day.day as number);
    const whole = await words(false);
    expect(whole).not.toMatch(/recorded/i);
    for (const text of [
      "26 Legend days. 388 battles.",
      "Best day +298 (Day 20) · worst −224 (Day 15)",
      "Across 194 attacks, you landed…",
      " 73% 3★ of 194 · −16.2 a defense · +298 best day",
    ])
      expect(whole).toContain(text);
    expect(await words(true)).toContain("26 recorded Legend days. 388 recorded battles.");
  });

  it("counts three stars only among attacks whose stars are known", async () => {
    const none = { "0": 0, "1": 0, "2": 0, "3": 0 };
    const payload = wrappedPayload();
    Object.assign(payload.season.totals, { attack_count: 8, defense_loss: null });
    payload.season.attack_stars = none;
    Object.assign(payload.league.offense, { yours: null, beats_percent: null });
    Object.assign(payload.league.defense, { yours: null, beats_percent: null });
    mocks.requestJson.mockResolvedValue(payload);
    const unknown = await renderRoute(await load(), "?view=all");
    expect(unknown).not.toContain("three-star attacks");
    expect(unknown).not.toContain("On the attack");
    expect(unknown).toContain("194 defenses with known stars");

    payload.season.attack_stars = { ...none, "2": 2, "3": 3 };
    const some = await renderRoute(await load(), "?view=all");
    expect(some).toContain("Across 5 attacks with known stars, you landed…");
    expect(some).toContain("60% of 5 attacks with known stars");
  });

  it("says the end bars also hold every finish beyond them", async () => {
    mocks.requestJson.mockResolvedValue(wrappedPayload());
    const html = await renderRoute(await load(), "?view=all");
    expect(html).toMatch(/>Under 5,200<\/text>.*>8,800 and up<\/text>/s);
    expect(html).toContain(
      "The first bar is everyone under 5,200, the last everyone on 8,800 and up.",
    );
  });

  it("calls a chart's only bar all finishes, as it holds those on both sides of it (review of the end bars)", async () => {
    const payload = wrappedPayload();
    Object.assign(payload.league.final_trophies, {
      players: 101,
      average: 5000,
      histogram: [{ from: 5000, to: 5050, count: 101 }],
      yours: 4950,
      beats_percent: 0,
      bucket: 0,
    });
    mocks.requestJson.mockResolvedValue(payload);
    const html = await renderRoute(await load(), "?view=all");
    expect(html).toContain(">All finishes</text>");
    expect(html).toContain("The one bar holds all finishes.");
    expect(html).not.toMatch(/under 5,050|5,000 and up/i);
  });

  it("drops only the detail slides once battle detail is retired", async () => {
    mocks.requestJson.mockResolvedValue({
      ...wrappedPayload(),
      detail: null,
      armies: null,
    });
    const data = await load();
    const deck = await renderRoute(data);
    expect(deck).toContain("Slide 6 of 6: Your Legend Persona");
    expect(deck).not.toContain("Signature army");
    const html = await renderRoute(data, "?view=all");
    expect(html).toContain("#1,234");
    expect(html).toContain("Attack times, armies and opponents are no longer kept");
    expect(html).not.toContain("Your danger hour");
    expect(html).not.toContain("Revenge Thrower");
  });

  it("waits for the official final rank instead of drawing cards", async () => {
    mocks.requestJson.mockResolvedValue(waitingPayload());
    const data = await load(
      `https://clashlens.example/players/%232PP/wrapped?season=${SEASON}`,
    );
    expect(mocks.requestJson).toHaveBeenCalledWith(
      `/v1/players/%232PP/wrapped?season=${SEASON}`,
      { method: "GET" },
    );
    const html = await renderRoute(data);
    expect(html).toContain("Season Wrapped isn&#x27;t ready yet");
    expect(html).toContain("Waiting for your official final rank from Clash of Clans.");
    expect(html).not.toContain("wr-deck");
    expect(html).not.toContain("wr-big");
    expect(html).not.toContain("#1,234");
    expect(html).not.toContain("Not published yet");
    expect(html).not.toContain("Download image");
  });

  it("says when a player has no finished Season or the Season is unknown", async () => {
    mocks.requestJson.mockResolvedValue({ ...waitingPayload(), waiting: [] });
    expect(await renderRoute(await load())).toContain("No Season Wrapped yet");

    mocks.requestJson.mockImplementation(async () => {
      throw new PythonApiError(404, { error: "season_not_found" });
    });
    const data = await load(`https://clashlens.example/players/%232PP/wrapped?season=1`);
    expect(data.missing).toBe("season");
    expect(await renderRoute(data)).toContain("Season not found");
  });

  it.each([
    [true, "/sundown/og-clashlens.png"],
    [false, "/images/og-clashlens.png"],
  ])("shares the site's own picture when the new look is %s", async (newLook, image) => {
    mocks.requestJson.mockResolvedValue(wrappedPayload());
    const tags = meta({
      loaderData: await load(),
      matches: [{ id: "root", loaderData: { newLook } }],
    } as never);
    expect(tags).toContainEqual({
      property: "og:image",
      content: `https://clashlens.example${image}`,
    });
  });

  it("sends the canonical address and a preview naming the Season", async () => {
    await expect(
      load("https://clashlens.example/players/2pp/wrapped"),
    ).rejects.toMatchObject({
      status: 301,
    });
    mocks.requestJson.mockResolvedValue(wrappedPayload());
    const data = await load();
    const tags = meta({ loaderData: data, matches: [] } as never) as Record<
      string,
      string
    >[];
    expect(tags).toContainEqual({
      title: "#2PP's Season Wrapped · 13 Jul – 9 Aug 2026 · Clash Lens",
    });
    expect(tags).toContainEqual(
      expect.objectContaining({
        property: "og:description",
        content: expect.stringContaining("Finished #1,234 on 8,893 trophies."),
      }),
    );
    expect(tags).toContainEqual(
      expect.objectContaining({
        property: "og:description",
        content: expect.stringContaining(
          "Three stars on 73% of 194 attacks with known stars.",
        ),
      }),
    );
  });
});

describe("the story's arc", () => {
  const season = () => mapWrapped(wrappedPayload(), TAG).story!.season;

  it("tells a comeback from the Season's low on the board to the final Reset", () => {
    const base = season();
    const days = base.days.map((day) => ({
      ...day,
      resetRank: day.day === 10 ? 10_321 : day.day === 28 ? 982 : 2_000,
    }));
    expect(storyArc({ ...base, days, trackedFinalRank: 982 })).toEqual({
      kind: "comeback",
      lowRank: 10_321,
      lowDay: 10,
      finalRank: 982,
      climbed: 9_339,
    });
    const small = days.map((day) => ({
      ...day,
      resetRank: day.day === 10 ? 1_400 : 982,
    }));
    expect(storyArc({ ...base, days: small, trackedFinalRank: 982 })).toEqual({
      kind: "peak",
      rank: 982,
      day: 1,
    });
  });

  it("falls back to the best Legend day without board places", () => {
    const base = season();
    const days = base.days.map((day) => ({ ...day, resetRank: null }));
    expect(storyArc({ ...base, days, trackedFinalRank: null })).toEqual({
      kind: "best-day",
      day: 20,
      netChange: 298,
    });
    expect(seasonMonth(base)).toBe("July");
  });

  it("leaves out slides whose numbers are unknown", () => {
    const story = mapWrapped(wrappedPayload(), TAG).story!;
    expect(storySlides(story)).toHaveLength(8);
    expect(storySlides({ ...story, detail: null, armies: null })).toEqual([
      "opening",
      "arc",
      "finish",
      "offense",
      "defense",
      "persona",
    ]);
  });
});

describe("Wrapped numbers", () => {
  it("puts each attack at the hour the viewer's own clock showed then", () => {
    const at = (time: string) => Date.parse(time) / 1000;
    const hoursOf = (times: string[], zone: string) =>
      localHours(times.map(at), zone).flatMap((count, hour) => (count ? [hour] : []));
    expect(hoursOf(["2026-08-01T18:15:00Z"], "Asia/Kolkata")).toEqual([23]);
    expect(hoursOf(["2026-08-01T18:45:00Z"], "Asia/Kolkata")).toEqual([0]);
    expect(hoursOf(["2026-10-24T22:45:00Z"], "Europe/London")).toEqual([23]);
    expect(hoursOf(["2026-10-25T22:45:00Z"], "Europe/London")).toEqual([22]);
  });

  it("keeps Avg and You apart and inside the chart", () => {
    expect(labelPlaces(100, 400, 600)).toEqual({ average: 100, you: 400 });
    expect(labelPlaces(300, 300, 600)).toEqual({ average: 271, you: 329 });
    expect(labelPlaces(2, 8, 600)).toEqual({ average: 28, you: 86 });
    expect(labelPlaces(598, 590, 600)).toEqual({ average: 572, you: 514 });
  });

  it("never rounds a share up and draws the poster from the same story", () => {
    expect(percent(0.899)).toBe("89%");
    expect(percent(1)).toBe("100%");
    const wrapped = mapWrapped(wrappedPayload(), TAG);
    const story = wrapped.story!;
    const facts = posterFacts(wrapped, story);
    expect(facts).toMatchObject({
      tag: TAG,
      badge: "Jul 2026 Wrapped",
      rank: "#1,234",
      trophies: "8,893",
      top: "Top 10% of players",
      ribbon: ["Recorded: 73% 3★ of 194", "−16.2 a defense", "+298 best day", "Thrower"],
    });
    expect(facts.days).toHaveLength(story.season.days.length);
    expect(facts.days.filter((day) => day.best)).toHaveLength(1);
    expect(facts.days.filter((day) => day.perfect)).toHaveLength(
      story.season.rhythm.perfectDays.length,
    );
    expect(posterDescription(facts)).toContain(
      "Brick Wall. Official final rank #1,234 on 8,893 trophies. Top 10% of players.",
    );
    const low = {
      ...story.league,
      finalTrophies: { ...story.league.finalTrophies!, beatsPercent: 40 },
    };
    expect(posterFacts(wrapped, { ...story, league: low }).top).toBeNull();
    expect(JSON.stringify(facts)).not.toMatch(/https?:|season=/);
  });
});
