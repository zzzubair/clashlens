import { describe, expect, it } from "vitest";
import cases from "../../../testdata/w6-presentation-parity.json";
import type { DayPresentation, RankedDaySummary } from "../../app/lib/contracts";
import { dayEnd, dayPresentation, dayReasons } from "../../app/lib/player-lookup-text";
import { mapDisplayEnd, mapPresentation } from "../../app/services/player-facts.server";
import { UNKNOWN_END, VERIFIED } from "../fixtures/player-route-data";

describe("Python's day labels", () => {
  const labels = {
    in_progress: "In progress",
    verified: "Verified",
    calculated: "Calculated",
    uncertain: "Uncertain",
    not_enrolled: "Not enrolled",
  };
  for (const [index, example] of cases
    .filter((c) => c.rule === "day_presentation")
    .entries()) {
    it(`renders the supplied day status ${index}`, () => {
      const presentation = mapPresentation(example.expected);
      expect(dayPresentation({ presentation, state: "Complete" }).status).toBe(
        labels[presentation.status],
      );
    });
  }
  it("gives every cause of an end reading that could not be judged, not one guess", () => {
    const base = cases.find((c) => c.rule === "day_presentation")!.expected as Record<
      string,
      unknown
    >;
    const presentation = mapPresentation({
      ...base,
      status: "calculated",
      is_current: false,
      reason_codes: ["end_reading_unverified"],
    });
    const day = dayPresentation({ presentation, state: "Complete" });
    expect(day.status).toBe("Calculated");
    expect(day.reasons).toEqual([
      "No trophy reading after this day could confirm its end: a battle may still have been landing, an attack's trophies may have shown late, part of a battle log could not be read, or the weekly raise to 5,000 hid the automatic defense loss.",
    ]);
  });
  it("rejects missing status and unknown statuses", () => {
    for (const value of [null, {}, { status: "Complete" }])
      expect(() => mapPresentation(value)).toThrow();
  });
});

describe("a saved day's status, reasons and end", () => {
  // A saved-Season day's facts, as Python sends them.
  const entry = (
    status: DayPresentation["status"],
    codes: string[] = [],
    extra = {},
  ) => ({
    presentation: { ...VERIFIED, status, battle_net: 26, reason_codes: codes },
    state: "Partial",
    attacks: 8,
    defenses: 8,
    ...extra,
  });

  it.each([
    [
      entry("uncertain", ["missing_end_baseline", "attack_star_total_mismatch"]),
      "Uncertain",
      [
        "Trophies at the end of this day were not recorded.",
        "Recorded attacks do not match the day's attack count.",
      ],
    ],
    [entry("uncertain"), "Uncertain", ["Some daily evidence is unavailable."]],
    [
      entry("uncertain", ["ranked_version_mismatch"]),
      "Uncertain",
      ["The evidence for this day conflicts."],
    ],
    [
      entry("uncertain", ["defense_count_exceeds_eight"], { defenses: 9 }),
      "Uncertain",
      [
        "Clash of Clans returned 9 defenses for this day, more than the usual 8, so this day is uncertain.",
      ],
    ],
    // Prodigi's Day 24: no start-of-day checks, but all 8 of each.
    [
      entry("calculated", [
        "missing_start_battle_log_baseline",
        "missing_start_baseline",
      ]),
      "Calculated",
      [
        "The battle log was not checked at the start of this day.",
        "Trophies at the start of this day were not recorded.",
      ],
    ],
    [
      entry("uncertain", ["missing_start_baseline", "perspective_disagreement"]),
      "Uncertain",
      [
        "Trophies at the start of this day were not recorded.",
        "The two players' battle logs disagree about a result.",
      ],
    ],
    [entry("verified"), "Verified", []],
  ])("labels a saved day %#, in plain words", (day, status, reasons) => {
    expect(dayPresentation(day)).toMatchObject({ status, reasons });
  });

  it("puts today's codes in plain words, never the codes themselves", () => {
    expect(
      dayReasons(["missing_end_battle_log_baseline", "new_unknown_code"], true),
    ).toEqual([
      "Ending evidence arrives after Reset.",
      "Some daily evidence is unavailable.",
    ]);
    expect(
      dayReasons(["ranked_day_state:Inconsistent", "ranked_day_state:Malformed"], false),
    ).toEqual([
      "The evidence for this day conflicts.",
      "Some saved evidence for this day could not be read.",
    ]);
  });

  const END_CASES = cases.filter((c) => c.rule === "display_end");
  const ended = (displayEnd: RankedDaySummary["displayEnd"]) =>
    ({
      presentation: VERIFIED,
      displayEnd,
      state: "Complete",
      offenseEvents: [],
      defenseEvents: [],
    }) as unknown as RankedDaySummary;
  const end = (index: number) => dayEnd(ended(mapDisplayEnd(END_CASES[index]!.expected)));

  it("ends each finished day on the next day's start", () => {
    expect(end(4)).toMatchObject({ trophies: 6000, status: "Verified", conflict: null });
    expect(end(8)).toMatchObject({ trophies: 5000, status: "Verified", conflict: null });
    // Demoted at the weekly Reset: the next day's start still ends this one.
    expect(end(3)).toMatchObject({ trophies: 5200, status: "Verified" });
  });

  it("names the battles' total, and the weekly raise's, when the next day starts elsewhere", () => {
    expect(end(1)).toMatchObject({
      trophies: 5992,
      status: "Uncertain",
      conflict: "Battles add up to 5,050; next day started at 5,992.",
    });
    expect(end(1).reasons[0]).toBe("Battles add up to 5,050; next day started at 5,992.");
    expect(end(7).conflict).toBe(
      "Battles add up to 4,968, which the weekly reset takes to 5,000; next day started at 4,968.",
    );
  });

  it("leaves a day's end unknown without the next day's start", () => {
    expect(dayEnd(ended(UNKNOWN_END)).trophies).toBeNull();
  });
});
