import { createElement } from "react";
import { Outlet, createStaticHandler } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { RankedBattleEvent, SavedDayBattles } from "../../app/lib/contracts";
import type { SeasonData, SeasonDay } from "../../app/lib/dashboard-cards";
import type { DashboardLoaderData, DashboardPreview } from "../../app/lib/dashboard-data";
import type { RootLoaderData } from "../../app/lib/root-data";
import DashboardRoute from "../../app/routes/dashboard";
import { defaultSettings, type CardId } from "../../app/lib/dashboard";
import { readSampleDay } from "../../app/services/sample-day.server";
import { linked } from "../fixtures/dashboard-data";
import { renderStaticRoute } from "../fixtures/static-route";

const savedDays = vi.hoisted(() => ({ asked: [] as string[] }));
vi.mock("../../app/services/players.server", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../app/services/players.server")>()),
  getPlayerDay: async (tag: string, day: string) => {
    savedDays.asked.push(`${tag} ${day}`);
    return DAY_23;
  },
}));

const TAG = "#2PP8Q0LV";
const SEASON_START_MS = Date.UTC(2030, 10, 30, 5);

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

const DAY_23: SavedDayBattles = {
  day: "2030-12-22",
  offenseEvents: [
    event("2030-12-23T00:52:06Z", 3, 100, 40, "Rival 1"),
    event("2030-12-23T01:19:43Z", 2, 92, 29, "Rival 2"),
    event("2030-12-23T01:47:25Z", 3, 100, 40, "Rival 3"),
    event("2030-12-23T02:11:58Z", 1, 77, 17, "Rival 4"),
    event("2030-12-23T02:40:31Z", 3, 100, 40, "Rival 5"),
    event("2030-12-23T03:08:14Z", 3, 100, 40, "Rival 6"),
    event("2030-12-23T03:33:47Z", 2, 86, 26, "Rival 7"),
    event("2030-12-23T04:06:29Z", 3, 100, 40, "Rival 8"),
  ],
  defenseEvents: [
    event("2030-12-22T07:12:50Z", 3, 100, -40, "Rival 9"),
    event("2030-12-22T09:05:33Z", 3, 100, -40, "Rival 10"),
    event("2030-12-22T11:48:16Z", 2, 84, -24, "Rival 11"),
    event("2030-12-22T14:22:09Z", 3, 100, -40, "Rival 12"),
    event("2030-12-22T16:51:44Z", 2, 95, -31, "Rival 13"),
    event("2030-12-22T18:30:27Z", 3, 100, -40, "Rival 14"),
    event("2030-12-22T21:14:02Z", 3, 100, -40, "Rival 15"),
    event("2030-12-23T00:26:38Z", 1, 66, -12, "Rival 16"),
  ],
  armyUnits: {},
};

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

describe("the Dashboard preview's full day, from the agreed redesign notes (show a full day of battles)", () => {
  it("replays the latest finished day with every battle saved, not the newest partial one", async () => {
    const read = await readSampleDay(SEASON, linked(TAG, { trophies: 5250, rank: 640 }));
    expect(savedDays.asked).toEqual([`${TAG} 2030-12-22`]);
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
});

describe("the today-first Dashboard, from the agreed redesign notes (trophies and rank once, the clock inside)", () => {
  async function render(
    preview: DashboardPreview,
    layout: CardId[] = ["legend-day", "legend-clock"],
  ) {
    const read = await readSampleDay(SEASON, linked(TAG, { trophies: 5250, rank: 640 }));
    const data: DashboardLoaderData = {
      kind: "signed-in",
      players: [linked(TAG, { name: "Sample Clasher", trophies: 5250, rank: 640 })],
      playersUnavailable: false,
      selectedTag: TAG,
      settings: { ...defaultSettings(), layout },
      cards: {
        "legend-day": {
          player: read!.player,
          day: read!.day,
          sample: read!.sample,
          calendar: null,
          range: null,
          rangeAtMs: null,
          projected: null,
        },
        "legend-clock": read!.clock,
        "heat-map": SEASON,
      },
      dayEndsMs: Date.UTC(2099, 0, 1, 5),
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

  it("puts the trophies, ranks, battles and clock in one Today card, with no second trophy strip", async () => {
    const html = await render({ layout: "today", day: "sample" });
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

  it("leaves the Season story out once Customise removes it, in either layout", async () => {
    const story = ["legend-day", "legend-clock", "heat-map"] satisfies CardId[];
    for (const layout of ["today", "current"] as const) {
      const preview = { layout, day: "sample" } as const;
      expect(await render(preview, story)).toContain(">Season story<");
      expect(await render(preview)).not.toContain(">Season story<");
    }
  });
});
