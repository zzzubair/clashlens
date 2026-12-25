import { afterEach, describe, expect, it, vi } from "vitest";

import type { RefreshStatus, RefreshWork } from "../../app/lib/contracts";
import {
  REFRESH_IDLE,
  REFRESH_TIMED_OUT,
  automaticRefreshFor,
  followUpRead,
  pollStatus,
  lookupWaitTick,
  playerRefreshStep,
  pollAnswer,
  pollThrew,
  refreshSettled,
  reloadedHere,
  shownRefreshStatus,
  spendRefreshKey,
  unspentRefreshKey,
  type PlayerRefresh,
  type PlayerRefreshEvent,
} from "../../app/lib/player-refresh";
import { isCanonicalUuid } from "../../app/lib/validation";
import { shouldRevalidate as rootReadsAgain } from "../../app/root";
import { shouldRevalidate as playerReadsAgain } from "../../app/routes/player";

const TAG = "#2PP";
const work = (state: RefreshWork["state"], workId = "work_1"): RefreshWork => ({
  kind: "refresh-work",
  workId,
  tag: TAG,
  state,
  progressPercent: 0,
  message: "",
  publishedAt: null,
});
const status = (state: RefreshWork["state"], workId = "work_1"): RefreshStatus => ({
  ...work(state, workId),
  kind: "refresh-status",
  player: null,
});
const refused = { error: { code: "rate_limited" as const, message: "Too soon." } };

function run(events: PlayerRefreshEvent[], from: PlayerRefresh = REFRESH_IDLE) {
  return events.reduce(playerRefreshStep, from);
}

describe("player Refresh", () => {
  it("goes submitted, polling, finished, and the page then reads itself", () => {
    const submitted = run([{ type: "submit", now: 1_000 }]);
    expect(submitted).toEqual({ phase: "submitted", deadline: 61_000 });
    expect(shownRefreshStatus(submitted, null)).toBeNull();
    expect(refreshSettled(submitted, false)).toBe(false);

    const polling = run(
      [{ type: "answered", now: 2_000, answer: work("queued"), tag: TAG }],
      submitted,
    );
    expect(polling).toMatchObject({ phase: "polling", deadline: 61_000 });
    expect(refreshSettled(polling, true)).toBe(false);

    const running = run([{ type: "polled", status: status("running") }], polling);
    expect(running.phase).toBe("polling");
    expect(run([{ type: "polled", status: status("running") }], running)).toBe(running);
    const finished = run([{ type: "polled", status: status("complete") }], running);
    expect(finished).toMatchObject({ phase: "finished", status: { state: "complete" } });
    expect(refreshSettled(finished, true)).toBe(true);
  });

  it.each(["failed", "unavailable"] as const)(
    "finishes when the work says %s, shown as a failure by its status",
    (state) => {
      const ended = run([
        { type: "submit", now: 0 },
        { type: "answered", now: 1, answer: work(state), tag: TAG },
      ]);
      expect(ended).toMatchObject({ phase: "finished", status: { state } });
    },
  );

  it("stops on a refused form, keeping nothing to show", () => {
    const stopped = run([
      { type: "submit", now: 0 },
      { type: "answered", now: 1, answer: refused, tag: TAG },
    ]);
    expect(stopped).toEqual({
      phase: "stopped",
      deadline: 60_000,
      status: null,
      failure: refused,
    });
    expect(refreshSettled(stopped, false)).toBe(true);
  });

  it("times out after a minute, keeping the last status shown", () => {
    const polling = run([
      { type: "submit", now: 0 },
      { type: "answered", now: 1, answer: work("running"), tag: TAG },
    ]);
    const timedOut = run([{ type: "timedOut" }], polling);
    expect(timedOut).toMatchObject({ phase: "stopped", failure: REFRESH_TIMED_OUT });
    expect(shownRefreshStatus(timedOut, null)).toMatchObject({ state: "running" });
    // An answer that lands after the minute is a time-out too.
    const late = run([
      { type: "submit", now: 0 },
      { type: "answered", now: 60_000, answer: work("queued"), tag: TAG },
    ]);
    expect(late).toMatchObject({
      phase: "stopped",
      status: null,
      failure: REFRESH_TIMED_OUT,
    });
    // A finished Refresh has nothing left to time out.
    const finished = run([
      { type: "submit", now: 0 },
      { type: "answered", now: 1, answer: work("complete"), tag: TAG },
    ]);
    expect(run([{ type: "timedOut" }], finished)).toBe(finished);
  });

  it("ignores answers it never asked for and status after polling ends", () => {
    expect(run([{ type: "answered", now: 0, answer: work("queued"), tag: TAG }])).toBe(
      REFRESH_IDLE,
    );
    const submitted = run([{ type: "submit", now: 0 }]);
    expect(
      run([{ type: "answered", now: 1, answer: work("queued"), tag: "#9QQ" }], submitted),
    ).toBe(submitted);
    expect(
      run([{ type: "answered", now: 1, answer: undefined, tag: TAG }], submitted),
    ).toBe(submitted);
    const stopped = run([{ type: "timedOut" }], submitted);
    expect(run([{ type: "polled", status: status("complete") }], stopped)).toBe(stopped);
  });

  it("follows a no-JS address, and a fresh read of it clears a failure", () => {
    expect(shownRefreshStatus(REFRESH_IDLE, status("queued"))).toMatchObject({
      state: "queued",
    });
    const following = run([
      { type: "loaderStatus", now: 5_000, status: status("queued") },
    ]);
    expect(following).toMatchObject({ phase: "polling", deadline: 65_000 });
    const failed = run([{ type: "pollFailed", failure: REFRESH_TIMED_OUT }], following);
    expect(failed.phase).toBe("stopped");
    // Read again, it keeps its first deadline and shows the newest status.
    const reread = run(
      [{ type: "loaderStatus", now: 9_000, status: status("complete") }],
      failed,
    );
    expect(reread).toMatchObject({ phase: "finished", deadline: 65_000 });
  });

  it("starts over on Refresh again after a failure", () => {
    const stopped = run([
      { type: "submit", now: 0 },
      { type: "answered", now: 1, answer: refused, tag: TAG },
      { type: "submit", now: 100_000 },
    ]);
    expect(stopped).toEqual({ phase: "submitted", deadline: 160_000 });
  });

  it("reads each status answer", () => {
    expect(pollAnswer(true, status("running"), "work_1", TAG)).toMatchObject({
      type: "polled",
    });
    expect(pollAnswer(false, refused, "work_1", TAG)).toEqual({
      type: "pollFailed",
      failure: refused,
    });
    expect(pollAnswer(true, { nonsense: true }, "work_1", TAG)).toMatchObject({
      failure: { error: { code: "unavailable" } },
    });
    expect(pollAnswer(true, status("running", "work_2"), "work_1", TAG)).toMatchObject({
      failure: { error: { code: "conflict" } },
    });
    expect(pollThrew(new DOMException("stop", "AbortError"))).toBeNull();
    expect(pollThrew(new TypeError("offline"))).toMatchObject({
      failure: { error: { code: "unavailable" } },
    });
  });
});

describe("the page read after a Refresh is sent", () => {
  const readsAgain = (
    form: Record<string, string>,
    next = "/players/%232PP",
    actionResult: RefreshWork | null = work("queued"),
  ) => {
    const formData = new FormData();
    for (const [name, value] of Object.entries(form)) formData.set(name, value);
    const sent = {
      currentUrl: new URL("https://clashlens.example/players/%232PP"),
      nextUrl: new URL(next, "https://clashlens.example"),
      formMethod: "POST",
      formAction: "/resources/players/%232PP/refresh",
      formData,
      actionResult,
      defaultShouldRevalidate: true,
    } as unknown as Parameters<typeof playerReadsAgain>[0];
    return [rootReadsAgain(sent), playerReadsAgain(sent)];
  };

  it("happens for the button and a reload, not for the automatic one", () => {
    expect(readsAgain({ idempotencyKey: "key" })).toEqual([true, true]);
    expect(readsAgain({ idempotencyKey: "key", trigger: "automatic" })).toEqual([
      false,
      false,
    ]);
  });

  it("still happens when the visitor is moving to another page or Season", () => {
    for (const next of ["/players/%239GJ", "/players/%232PP?season=2026-09", "/crews"]) {
      expect(readsAgain({ trigger: "automatic" }, next)).toEqual([true, true]);
    }
  });

  it("still happens when the automatic Refresh was turned away without work", () => {
    expect(readsAgain({ trigger: "automatic" }, undefined, null)).toEqual([true, true]);
  });

  it("sends a new key once the page's own is spent, on browsers without randomUUID too", () => {
    const key = "7f0c0f6e-3b7a-4c5d-9e21-0a1b2c3d4e5f";
    expect(unspentRefreshKey(key)).toBe(key);
    spendRefreshKey(key);
    const fresh = Array.from({ length: 50 }, () => unspentRefreshKey(key));
    expect(new Set([key, ...fresh]).size).toBe(51);
    expect(fresh.every(isCanonicalUuid)).toBe(true);
  });
});

describe("first lookup wait", () => {
  it("reads each second, never two at once, and gives up after a minute", () => {
    expect(lookupWaitTick(0, 1_000, false)).toBe("read");
    expect(lookupWaitTick(0, 2_000, true)).toBe("hold");
    expect(lookupWaitTick(0, 59_999, false)).toBe("read");
    expect(lookupWaitTick(0, 60_000, true)).toBe("exhaust");
  });
});

describe("one automatic Refresh per visit", () => {
  it("sends on reload, on old data, and skips recent data", () => {
    expect(automaticRefreshFor(10, true)).toEqual({ trigger: "reload" });
    expect(automaticRefreshFor(61, false)).toEqual({ trigger: "automatic" });
    expect(automaticRefreshFor(60, false)).toBeNull();
  });

  it("counts only a reload of this same address", () => {
    const here = "https://clashlens.net/players/%232PP";
    expect(reloadedHere({ type: "reload", name: here }, "/players/%232PP")).toBe(true);
    expect(reloadedHere({ type: "reload", name: here }, "/players/%239QQ")).toBe(false);
    expect(reloadedHere({ type: "navigate", name: here }, "/players/%232PP")).toBe(false);
    expect(reloadedHere(undefined, "/players/%232PP")).toBe(false);
  });
});

describe("reading the page after a Refresh completes", () => {
  it("reads now when no read is underway", () => {
    let reads = 0;
    const followUp = followUpRead(() => reads++);
    followUp.request(false);
    followUp.settled();
    expect(reads).toBe(1);
  });

  it("reads once more after a read that was already underway, however many checks it missed", () => {
    let reads = 0;
    const followUp = followUpRead(() => reads++);
    followUp.request(true);
    followUp.request(true);
    followUp.request(true);
    expect(reads).toBe(0);
    followUp.settled();
    expect(reads).toBe(1);
    followUp.settled();
    expect(reads).toBe(1);
  });
});

describe("checking Refresh status", () => {
  afterEach(() => vi.useRealTimers());

  it("checks every half second for the whole minute, one read at a time", async () => {
    vi.useFakeTimers({ now: 0 });
    const starts: number[] = [];
    let open = 0;
    let most = 0;
    const stop = pollStatus(
      async () => {
        starts.push(Date.now());
        open++;
        most = Math.max(most, open);
        await new Promise((resolve) => setTimeout(resolve, 100));
        open--;
      },
      () => Date.now() >= 60_000,
    );
    await vi.advanceTimersByTimeAsync(10_000);
    stop();
    const gaps = starts.slice(1).map((at, i) => at - starts[i]!);
    expect(gaps.length).toBeGreaterThan(15);
    expect(new Set(gaps)).toEqual(new Set([600]));
    expect(most).toBe(1);
  });

  it("cancels a stalled read after 8 seconds and the read underway on stop", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    const stop = pollStatus(
      (signal) =>
        new Promise<void>((resolve) => {
          signals.push(signal);
          signal.addEventListener("abort", () => resolve());
        }),
      () => false,
    );
    await vi.advanceTimersByTimeAsync(8_000);
    expect(signals[0]!.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(500);
    expect(signals).toHaveLength(2);
    stop();
    expect(signals[1]!.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(signals).toHaveLength(2);
  });
});
