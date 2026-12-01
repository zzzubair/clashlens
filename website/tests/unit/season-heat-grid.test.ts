import { describe, expect, it } from "vitest";
import { heatCells, type SeasonData } from "../../app/lib/dashboard-cards";

// Day 1 began at the 05:00 UTC Reset on 1 October.
const START = Date.UTC(2026, 9, 1, 5);
const season = (days: SeasonData["days"], today = 9): SeasonData => ({
  dayCount: 28,
  endMs: null,
  windows: { "3": null, "7": null, season: null },
  averages: { offense: 301.6666666666667, defense: -256 },
  today,
  startMs: START,
  days,
});
const day = (number: number, net: number, changes = {}) => ({
  day: number,
  kind: "played" as const,
  attackSlots: 8,
  maximumAttackGain: 320,
  attacks: 8,
  defenses: 8,
  offense: 300,
  defense: net - 300,
  net,
  triples: 6,
  held: 4,
  endTrophies: 5000 + net,
  rank: null,
  hits: [],
  ...changes,
});

describe("Season heat map", () => {
  it("gives equal days one colour, a lone day its sign, and leaves shields out", () => {
    const cells = heatCells(
      season([
        day(1, 10),
        day(2, 10),
        day(3, 30),
        day(4, 0, { kind: "shield", attacks: 0, defenses: 0 }),
        day(5, -20),
      ]),
      "net",
    );
    expect(cells.slice(0, 5).map((cell) => [cell.kind, cell.shade])).toEqual([
      ["played", 0.5],
      ["played", 0.5],
      ["played", 1],
      ["shield", null],
      ["played", 0],
    ]);
    expect(heatCells(season([day(1, 40)]), "net")[0]!.shade).toBe(1);
  });

  it("ranks a day with no battles but an automatic loss, not as a shield day", () => {
    const quiet = { attacks: 0, defenses: 0, offense: 0, defense: 0 };
    const lost = day(3, -304, quiet);
    const cells = heatCells(
      season([day(1, 40), day(2, 0, { ...quiet, kind: "shield" }), lost]),
      "net",
    );
    expect(cells.slice(0, 3).map((cell) => [cell.kind, cell.shade])).toEqual([
      ["played", 1],
      ["shield", null],
      ["played", 0],
    ]);
  });
});
