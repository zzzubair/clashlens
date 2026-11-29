import { describe, expect, it, vi } from "vitest";

import type { ArmyVariantExamples } from "../../app/lib/contracts";
import type { PlayerArmies } from "../../app/lib/dashboard-armies";
import {
  armyDaysShown,
  armyDaysStart,
  armyDaysStep,
  type ArmyDaysEvent,
} from "../../app/components/ArmyCards";
import { useBasesDay } from "../../app/components/OpponentsCard";
import { variantExamplesRead } from "../../app/components/VariantExamples";

const hooks = vi.hoisted(() => ({ slots: [] as unknown[], next: 0 }));

vi.mock(import("react"), async (original) => ({
  ...(await original()),
  useState: ((initial: unknown) => {
    const slot = hooks.next++;
    if (!(slot in hooks.slots)) hooks.slots[slot] = initial;
    const set = (value: unknown) => {
      hooks.slots[slot] = typeof value === "function" ? value(hooks.slots[slot]) : value;
    };
    return [hooks.slots[slot], set];
  }) as never,
  useRef: ((current: unknown) => {
    const slot = hooks.next++;
    if (!(slot in hooks.slots)) hooks.slots[slot] = { current };
    return hooks.slots[slot];
  }) as never,
  useEffect: () => {},
}));

function redraw(tag: string) {
  hooks.next = 0;
  return useBasesDay(tag);
}

const armies = (days: number | "season") => ({ days }) as unknown as PlayerArmies;
const PAGE = armies(3);

const run = (events: ArmyDaysEvent[]) => events.reduce(armyDaysStep, armyDaysStart(PAGE));

describe("Armies card days", () => {
  it("keeps the shown numbers while other days load, then shows them", () => {
    const loading = run([{ type: "choose", ask: 1, days: 7, initial: PAGE }]);
    expect(loading).toMatchObject({ phase: "loading", days: 7 });
    expect(armyDaysShown(loading)).toBe(PAGE);
    const week = armies(7);
    const ready = armyDaysStep(loading, {
      type: "answered",
      ask: 1,
      days: 7,
      armies: week,
    });
    expect(ready).toMatchObject({ phase: "ready", days: 7 });
    expect(armyDaysShown(ready)).toBe(week);
  });

  it("shows only the newest choice's answer", () => {
    const week = armies(7);
    const state = run([
      { type: "choose", ask: 1, days: 7, initial: PAGE },
      { type: "choose", ask: 2, days: "season", initial: PAGE },
      { type: "answered", ask: 1, days: 7, armies: week },
    ]);
    expect(state).toMatchObject({ phase: "loading", days: "season" });
    // Still the numbers on screen when 7 days was picked.
    expect(armyDaysShown(state)).toBe(PAGE);
  });

  it("returns to the page's own days at once, and a failed read can be retried", () => {
    const back = run([
      { type: "choose", ask: 1, days: 7, initial: PAGE },
      { type: "choose", ask: 2, days: 3, initial: PAGE },
      { type: "answered", ask: 1, days: 7, armies: armies(7) },
    ]);
    expect(back).toEqual({ phase: "ready", ask: 2, days: 3, armies: PAGE });
    const failed = run([
      { type: "choose", ask: 1, days: 7, initial: PAGE },
      { type: "answered", ask: 1, days: 7, armies: null },
    ]);
    expect(armyDaysShown(failed)).toBeNull();
    const retry = armyDaysStep(failed, {
      type: "choose",
      ask: 2,
      days: 7,
      initial: PAGE,
    });
    expect(retry).toMatchObject({ phase: "loading", shown: null });
  });
});

describe("Bases you attacked days", () => {
  it("asks for a day once while its read is on its way", () => {
    vi.useFakeTimers();
    const fetch = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetch);
    try {
      hooks.slots = [];
      redraw("#2PP").choose(3);
      vi.advanceTimersByTime(400);
      expect(fetch).toHaveBeenCalledTimes(1);
      const day3 = redraw("#2PP");
      expect(day3.chosen).toBe(3);
      day3.choose(null);
      const today = redraw("#2PP");
      expect(today.chosen).toBeNull();
      today.choose(3);
      vi.advanceTimersByTime(400);
      expect(redraw("#2PP").chosen).toBe(3);
      expect(fetch).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });
});

describe("variant example armies", () => {
  it("loads, then shows or fails", () => {
    const examples = { rule: "", groups: [] } as unknown as ArmyVariantExamples;
    expect(variantExamplesRead(undefined)).toEqual({ phase: "loading" });
    expect(variantExamplesRead({ examples: null })).toEqual({ phase: "failed" });
    expect(variantExamplesRead({ examples })).toEqual({ phase: "ready", examples });
  });
});
