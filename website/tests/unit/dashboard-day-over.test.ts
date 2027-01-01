import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { DashboardLoaderData } from "../../app/lib/dashboard-data";

const hooks = vi.hoisted(() => ({
  states: [] as unknown[],
  effects: [] as { deps?: unknown[]; cleanup?: () => void }[],
  pending: [] as (() => void)[],
  index: 0,
  redraws: 0,
  data: null as unknown,
}));

vi.mock("react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react")>()),
  useState: (initial: unknown) => {
    const slot = hooks.index++;
    if (!(slot in hooks.states)) hooks.states[slot] = initial;
    return [
      hooks.states[slot],
      (next: unknown) => {
        const value =
          typeof next === "function"
            ? (next as (old: unknown) => unknown)(hooks.states[slot])
            : next;
        if (Object.is(value, hooks.states[slot])) return;
        hooks.states[slot] = value;
        hooks.redraws++;
      },
    ];
  },
  useEffect: (effect: () => (() => void) | undefined, deps?: unknown[]) => {
    const slot = hooks.index++;
    const last = hooks.effects[slot];
    if (last && deps?.every((value, index) => Object.is(value, last.deps?.[index])))
      return;
    hooks.pending.push(() => {
      last?.cleanup?.();
      hooks.effects[slot] = { deps, cleanup: effect() };
    });
  },
}));
vi.mock("react-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router")>()),
  useLoaderData: () => hooks.data,
}));

import DashboardRoute from "../../app/routes/dashboard";

const RESET = Date.parse("2026-10-07T05:00:00Z");
const NEXT_RESET = RESET + 86_400_000;

function drawAndReadDayOver(): boolean {
  hooks.index = 0;
  const page = DashboardRoute() as ReactElement<{ dayOver: boolean }>;
  for (const run of hooks.pending.splice(0)) run();
  return page.props.dayOver;
}

function load(dayEndsMs: number, cards: object = {}) {
  hooks.data = {
    kind: "signed-in",
    dayEndsMs,
    cards,
  } as Partial<DashboardLoaderData>;
}

beforeEach(() => {
  vi.useFakeTimers({ now: RESET - 65_000 });
  vi.stubGlobal("window", globalThis);
  Object.assign(hooks, { states: [], effects: [], pending: [], redraws: 0 });
});

afterEach(() => {
  for (const effect of hooks.effects) effect?.cleanup?.();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("redraws only when the Legend day ends, then stops checking", () => {
  load(RESET);
  expect(drawAndReadDayOver()).toBe(false);
  vi.advanceTimersByTime(60_000);
  expect(hooks.redraws).toBe(0);
  vi.advanceTimersByTime(30_000);
  expect(hooks.redraws).toBe(1);
  expect(drawAndReadDayOver()).toBe(true);
  expect(vi.getTimerCount()).toBe(0);
});

it("sees on its first check after sleep that the day ended", () => {
  load(RESET);
  drawAndReadDayOver();
  vi.setSystemTime(RESET + 7_200_000);
  vi.advanceTimersByTime(30_000);
  expect(hooks.redraws).toBe(1);
  expect(drawAndReadDayOver()).toBe(true);
});

it("checks the new player's day after a switch", () => {
  load(RESET);
  drawAndReadDayOver();
  load(NEXT_RESET);
  expect(drawAndReadDayOver()).toBe(false);
  vi.advanceTimersByTime(120_000);
  expect(hooks.redraws).toBe(0);
  vi.setSystemTime(NEXT_RESET);
  vi.advanceTimersByTime(30_000);
  expect(drawAndReadDayOver()).toBe(true);
});

it("takes the day's end from a card read before the Reset that answers after it", async () => {
  let answer!: (read: object) => void;
  const card = new Promise((resolve) => (answer = resolve));
  load(Number.POSITIVE_INFINITY, { goal: card });
  expect(drawAndReadDayOver()).toBe(false);
  expect(vi.getTimerCount()).toBe(0);
  vi.setSystemTime(RESET + 1_000);
  answer({ calendar: { day_end: new Date(RESET).toISOString() } });
  await vi.advanceTimersByTimeAsync(0);
  expect(hooks.redraws).toBe(1);
  expect(drawAndReadDayOver()).toBe(true);
});
