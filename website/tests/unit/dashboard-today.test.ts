import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Outlet, createStaticHandler } from "react-router";
import { describe, expect, it } from "vitest";

import type { RankedBattleEvent, RankedDaySummary } from "../../app/lib/contracts";
import { SeasonDaysBoard } from "../../app/components/SeasonDaysBoard";
import type { PlayerDay } from "../../app/lib/dashboard";
import type { SeasonData, SeasonDay } from "../../app/lib/dashboard-cards";
import type { DashboardLoaderData, DashboardPreview } from "../../app/lib/dashboard-data";
import type { RootLoaderData } from "../../app/lib/root-data";
import DashboardRoute from "../../app/routes/dashboard";
import {
  defaultSettings,
  type CardId,
  type DashboardSettings,
} from "../../app/lib/dashboard";
import {
  DASHBOARD_VIEWING,
  dashboardEditStep,
} from "../../app/components/DashboardState";
import { sampleDay } from "../../app/services/dashboard.server";
import { emptyDay, linked } from "../fixtures/dashboard-data";
import { renderStaticRoute } from "../fixtures/static-route";

const TAG = "#2PP8Q0LV";
const SEASON_START_MS = Date.UTC(2030, 10, 30, 5);
const PLAYER = linked(TAG, { name: "Sample Clasher", trophies: 5250, rank: 640 });

const event = (
  at: string,
  stars: number,
  destruction: number,
  trophyChange: number,
  opponent: string,
): RankedBattleEvent => ({
  battleId: `${at} ${opponent}`,
  battleTimestamp: at,
  opponent: { tag: "#2PP", name: opponent },
  destructionPercentage: destruction,
  stars,
  trophyChange,
  perspectiveDisagreement: false,
});

const DAY_22_ATTACKS = [
  event("2030-12-22T00:41:12Z", 3, 100, 40, "Rival 1"),
  event("2030-12-22T01:05:37Z", 2, 88, 27, "Rival 2"),
  event("2030-12-22T01:22:04Z", 3, 100, 40, "Rival 3"),
  event("2030-12-22T01:58:49Z", 3, 100, 40, "Rival 4"),
  event("2030-12-22T02:30:15Z", 1, 64, 11, "Rival 5"),
  event("2030-12-22T03:02:58Z", 3, 100, 40, "Rival 6"),
  event("2030-12-22T03:44:21Z", 2, 95, 30, "Rival 7"),
  event("2030-12-22T04:12:36Z", 3, 100, 40, "Rival 8"),
];
const DAY_22_DEFENSES = [
  event("2030-12-21T08:14:09Z", 3, 100, -40, "Rival 9"),
  event("2030-12-21T09:47:31Z", 2, 90, -28, "Rival 10"),
  event("2030-12-21T13:02:18Z", 3, 100, -40, "Rival 11"),
  event("2030-12-21T15:36:44Z", 2, 81, -22, "Rival 12"),
  event("2030-12-21T17:20:05Z", 3, 100, -40, "Rival 13"),
  event("2030-12-21T19:55:52Z", 1, 58, -9, "Rival 14"),
  event("2030-12-21T22:08:27Z", 3, 100, -40, "Rival 15"),
  event("2030-12-22T01:31:40Z", 2, 93, -30, "Rival 16"),
];
const DAY_23_ATTACKS = [
  event("2030-12-23T00:52:06Z", 3, 100, 40, "Rival 17"),
  event("2030-12-23T01:19:43Z", 2, 92, 29, "Rival 18"),
  event("2030-12-23T01:47:25Z", 3, 100, 40, "Rival 19"),
  event("2030-12-23T02:11:58Z", 1, 77, 17, "Rival 20"),
  event("2030-12-23T02:40:31Z", 3, 100, 40, "Rival 21"),
  event("2030-12-23T03:08:14Z", 3, 100, 40, "Rival 22"),
  event("2030-12-23T03:33:47Z", 2, 86, 26, "Rival 23"),
  event("2030-12-23T04:06:29Z", 3, 100, 40, "Rival 24"),
];
const DAY_23_DEFENSES = [
  event("2030-12-22T07:12:50Z", 3, 100, -40, "Rival 25"),
  event("2030-12-22T09:05:33Z", 3, 100, -40, "Rival 26"),
  event("2030-12-22T11:48:16Z", 2, 84, -24, "Rival 27"),
  event("2030-12-22T14:22:09Z", 3, 100, -40, "Rival 28"),
  event("2030-12-22T16:51:44Z", 2, 95, -31, "Rival 29"),
  event("2030-12-22T18:30:27Z", 3, 100, -40, "Rival 30"),
  event("2030-12-22T21:14:02Z", 3, 100, -40, "Rival 31"),
  event("2030-12-23T00:26:38Z", 1, 66, -12, "Rival 32"),
];

const summary = (
  dayNumber: number,
  [attacks, defenses]: [RankedBattleEvent[], RankedBattleEvent[]],
  confirmed: boolean,
): RankedDaySummary => ({
  dayNumber,
  label: `Day ${dayNumber}`,
  presentation: null,
  displayEnd: null,
  start: new Date(SEASON_START_MS + (dayNumber - 1) * 86_400_000).toISOString(),
  end: new Date(SEASON_START_MS + dayNumber * 86_400_000).toISOString(),
  seasonId: null,
  state: confirmed ? "Complete" : "Live",
  offense: { attacks: attacks.length, threeStars: null, trophyGain: null },
  defense: { defenses: defenses.length, threeStarsAgainst: null, trophyLoss: null },
  trophyChange: null,
  battlesComplete: confirmed,
  offenseEvents: attacks,
  defenseEvents: defenses,
  completeness: { state: confirmed ? "complete" : "partial", reason: "" },
});

const DAY_22 = summary(22, [DAY_22_ATTACKS, DAY_22_DEFENSES], true);
const DAY_23 = summary(23, [DAY_23_ATTACKS, DAY_23_DEFENSES], true);
const DAY_24 = summary(
  24,
  [[], [event("2030-12-23T08:03:55Z", 3, 100, -40, "Rival 33")]],
  false,
);

const played = (
  day: number,
  [offense, defense, net]: [number, number, number],
  [endTrophies, rank]: [number, number],
): SeasonDay => ({
  day,
  kind: "played",
  attackSlots: 8,
  maximumAttackGain: 320,
  attacks: 8,
  defenses: 8,
  offense,
  defense,
  net,
  triples: null,
  held: null,
  endTrophies,
  rank,
  hits: null,
});

const SEASON: SeasonData = {
  dayCount: 28,
  endMs: null,
  windows: { "3": null, "7": null, season: null },
  averages: { offense: null, defense: null },
  today: 26,
  startMs: SEASON_START_MS,
  days: [
    played(21, [271, -240, 31], [5268, 402]),
    played(22, [268, -249, 19], [5287, 371]),
    played(23, [272, -267, 5], [5292, 388]),
    {
      ...played(24, [0, -40, 0], [0, 0]),
      kind: "missing",
      attacks: 0,
      defenses: 1,
      net: null,
      endTrophies: null,
      rank: null,
    },
  ],
};

const page = (recentDays: RankedDaySummary[]) => ({
  recentDays,
  seasonDays: [],
  dashboardSeason: SEASON,
});

describe("the Dashboard preview's full day, from the agreed redesign notes (show a full day of battles)", () => {
  it("replays the latest finished day with every battle saved, not the newest partial one", () => {
    const read = sampleDay(page([DAY_24, DAY_23, DAY_22]), PLAYER);
    expect(read?.sample).toEqual({ day: 23, asOfMs: Date.parse("2030-12-23T04:07:29Z") });
    expect(read?.player).toMatchObject({ trophies: 5292, rank: 388 });
    expect(read?.day).toMatchObject({
      dayNumber: 23,
      dayStartMs: Date.UTC(2030, 11, 22, 5),
      net: 5,
      lastResetRank: 371,
      trophies: 5292,
    });
    expect(read?.clock.battles.map((battle) => battle.trophyChange)).toEqual([
      40, 29, 40, 17, 40, 40, 26, 40, -40, -40, -24, -40, -31, -40, -40, -12,
    ]);
  });

  it("passes over a day whose battles are not all confirmed or that lacks an attack, from the review", () => {
    const unconfirmed = { ...DAY_23, battlesComplete: false };
    const short = summary(23, [DAY_23_ATTACKS.slice(1), DAY_23_DEFENSES], true);
    for (const day23 of [unconfirmed, short])
      expect(sampleDay(page([DAY_24, day23, DAY_22]), PLAYER)?.sample.day).toBe(22);
    expect(sampleDay(page([DAY_24]), PLAYER)).toBeNull();
  });

  it("never pairs last Season's day with this Season's same day number, from the review (one real day)", () => {
    const SEASON_MS = 28 * 86_400_000;
    const earlier = (at: string) => new Date(Date.parse(at) - SEASON_MS).toISOString();
    const shift = (events: RankedBattleEvent[]) =>
      events.map((e) => ({ ...e, battleTimestamp: earlier(e.battleTimestamp) }));
    const lastSeason23: RankedDaySummary = {
      ...DAY_23,
      start: earlier(DAY_23.start),
      end: earlier(DAY_23.end!),
      offenseEvents: shift(DAY_23_ATTACKS),
      defenseEvents: shift(DAY_23_DEFENSES),
    };
    const short = summary(23, [DAY_23_ATTACKS.slice(1), DAY_23_DEFENSES], true);
    expect(sampleDay(page([DAY_24, short, lastSeason23]), PLAYER)).toBeNull();
  });

  it("stops the replay just before Reset when the last battle is in the final minute, from the review", () => {
    const late = event("2030-12-23T04:59:40Z", 3, 100, 40, "Rival 34");
    const day23 = summary(
      23,
      [[...DAY_23_ATTACKS.slice(0, 7), late], DAY_23_DEFENSES],
      true,
    );
    const read = sampleDay(page([day23]), PLAYER);
    expect(read?.sample.asOfMs).toBe(Date.UTC(2030, 11, 23, 5) - 1);
    expect(read?.clock.battles.every((battle) => battle.at <= read.sample.asOfMs)).toBe(
      true,
    );
  });
});

describe("the today-first Dashboard, from the agreed redesign notes (trophies and rank once, the clock inside)", () => {
  async function render(
    preview: DashboardPreview,
    layout: DashboardSettings["layout"] = ["legend-day", "legend-clock"],
    {
      dayEndsMs = Date.UTC(2099, 0, 1, 5),
      heatMap = SEASON,
      live,
    }: { dayEndsMs?: number; heatMap?: SeasonData | null; live?: PlayerDay } = {},
  ) {
    const sampled = sampleDay(page([DAY_24, DAY_23, DAY_22]), PLAYER)!;
    const read = live
      ? {
          player: PLAYER,
          day: live,
          sample: undefined,
          clock: { ...live, observedAtMs: null },
        }
      : sampled;
    const data: DashboardLoaderData = {
      kind: "signed-in",
      players: [PLAYER],
      playersUnavailable: false,
      selectedTag: TAG,
      settings: { ...defaultSettings(), layout },
      cards: {
        "legend-day": {
          player: read.player,
          day: read.day,
          sample: read.sample,
          calendar: null,
          range: null,
          rangeAtMs: null,
          projected: null,
        },
        "legend-clock": read.clock,
        "heat-map": heatMap,
      },
      dayEndsMs,
      leftPlayer: null,
      idempotencyKey: "3be934b5-68fa-4741-8c7b-e03592e4ad70",
      preview,
    };
    const root: Partial<RootLoaderData> = { newLook: true };
    const handler = createStaticHandler([
      {
        id: "root",
        path: "/",
        loader: () => root,
        Component: () => createElement(Outlet),
        children: [{ index: true, Component: DashboardRoute, loader: () => data }],
      },
    ]);
    return renderStaticRoute(
      handler,
      await handler.query(new Request("https://clashlens.example/")),
    );
  }
  const TODAY = { layout: "today", day: "sample" } as const;
  const blocks = (html: string) =>
    [
      ...html.matchAll(
        /aria-label="(Today|Near you)"|data-card="(bases|armies-defense)"|(>Season story<)/g,
      ),
    ].map((match) => match[1] ?? match[2] ?? "story");

  it("puts the trophies, ranks, battles and clock in one Today card, with no second trophy strip", async () => {
    const html = await render(TODAY);
    const today = html.split('aria-label="Today"')[1]!.split("</section>")[0];
    expect(html).not.toContain('class="da-deck');
    expect(today).toContain('data-card="legend-day"');
    expect(today).toContain('data-card="legend-clock"');
    expect(today).toContain("5,292");
    expect(today).toContain("Sample: a finished day replayed");
    expect(html.match(/aria-label="Today"/g)).toHaveLength(1);
  });

  it("keeps the trophy strip and separate cards when the switch says Current", async () => {
    const html = await render({ layout: "current", day: "sample" });
    expect(html).toContain('class="da-deck');
    expect(html).not.toContain('aria-label="Today"');
  });

  it("hides yesterday's net in the Current header once Reset passes, as the account tabs do", async () => {
    const current = { layout: "current", day: "live" } as const;
    const net = (html: string) => html.match(/>Net today<\/dt><dd[^>]*>([^<]*)</)?.[1];
    expect(net(await render(current))).toBe("+46");
    expect(
      net(await render(current, undefined, { dayEndsMs: Date.UTC(2020, 0, 1, 5) })),
    ).toBe("–");
  });

  it("tells a known empty early day (0/8) from one not read yet (–/8), from the agreed notes", async () => {
    const live = { layout: "today", day: "live" } as const;
    const today = async (day: PlayerDay) => {
      const html = await render(live, undefined, { live: day });
      return html
        .split('aria-label="Today"')[1]!
        .split("</section>")[0]!
        .replace(/<[^>]+>/g, " ")
        .replace(/\s+/g, " ");
    };
    const empty = await today(emptyDay({ attacks: 0, defenses: 0, net: 0 }));
    expect(empty).toContain("Attacks 0/8");
    expect(empty).toContain("Defenses 0/8");
    expect(empty).not.toContain("–/8");
    const unread = await today(emptyDay());
    expect(unread).toContain("Attacks –/8");
    expect(unread).toContain("Defenses –/8");
    expect(unread).not.toContain("0/8");
  });

  it("shows the Season story only while the layout holds it, even on its own, in either layout", async () => {
    for (const layout of ["today", "current"] as const) {
      const preview = { layout, day: "sample" } as const;
      expect(await render(preview, ["legend-day", "legend-clock", "heat-map"])).toContain(
        ">Season story<",
      );
      expect(await render(preview)).not.toContain(">Season story<");
      const alone = await render(preview, ["heat-map"]);
      expect(alone).toContain(">Season story<");
      expect(alone).not.toContain("Your dashboard is empty");
    }
  });

  it("offers Try again when the Season story cannot be read, in either layout, from the review", async () => {
    for (const layout of ["today", "current"] as const) {
      const html = await render({ layout, day: "sample" }, ["heat-map"], {
        heatMap: null,
      });
      const story = html.split('aria-label="Season story"')[1]?.split("</section>")[0];
      expect(story).toContain("This card could not be loaded right now.");
      expect(story).toContain(">Try again</button>");
      expect(html).not.toContain("Your dashboard is empty");
    }
  });

  it("leads with Today by default but follows an order saved in Customise, from the review", async () => {
    expect(blocks(await render(TODAY, "default"))).toEqual([
      "Today",
      "Near you",
      "bases",
      "story",
      "armies-defense",
    ]);
    const saved: CardId[] = ["armies-defense", "heat-map", "goal", "bases", "legend-day"];
    expect(blocks(await render(TODAY, saved))).toEqual([
      "armies-defense",
      "story",
      "Near you",
      "bases",
      "Today",
    ]);
  });

  it("moves one card in Customise without swapping the others out of the new order, from the review", async () => {
    let edit = dashboardEditStep(DASHBOARD_VIEWING, { type: "customise", layout: null });
    edit = dashboardEditStep(edit, { type: "dragStart", card: "armies-defense" });
    edit = dashboardEditStep(edit, {
      type: "dragOver",
      over: "bases",
      before: true,
      today: true,
    });
    const draft = edit.mode === "editing" ? edit.draft : null;
    expect(draft).toEqual([
      "legend-day",
      "legend-clock",
      "rivals-watch",
      "goal",
      "armies-defense",
      "bases",
      "heat-map",
    ]);
    expect(blocks(await render(TODAY, draft as CardId[]))).toEqual([
      "Today",
      "Near you",
      "armies-defense",
      "bases",
      "story",
    ]);
  });

  it("keeps the day card's countdown without the clock and the sample label without the day card, from the review", async () => {
    expect(await render(TODAY, ["legend-day"])).toContain("legend-day-countdown");
    expect(await render(TODAY)).not.toContain("legend-day-countdown");
    expect(await render(TODAY, ["legend-clock"])).toContain(
      "Sample: Legend day 23 replayed",
    );
  });

  it("keeps the clock card's time zone when the clock stands without the day card, from the review", async () => {
    expect(await render(TODAY, ["legend-clock"])).toContain(
      '<span title="Times on the dial">UTC time</span>',
    );
    expect(await render(TODAY)).not.toContain("Times on the dial");
  });
});

describe("the Season story when the Season's day is unknown, from the review (accuracy)", () => {
  it("says the days are not known instead of marking Day 1 as today", () => {
    const now = { trophies: 5250, rank: 640 };
    const known = renderToStaticMarkup(
      createElement(SeasonDaysBoard, { data: SEASON, now }),
    );
    expect(known).toContain(">Today<");
    expect(known).toContain("5,268");
    const unknown = renderToStaticMarkup(
      createElement(SeasonDaysBoard, { data: { ...SEASON, today: null }, now }),
    );
    expect(unknown).toContain("This Season&#x27;s days are not known yet.");
    expect(unknown).not.toContain(">Today<");
    expect(unknown).not.toContain("5,268");
  });
});
