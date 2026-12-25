import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const posthog = vi.hoisted(() => ({ capture: vi.fn(), forget: vi.fn() }));
const startPostHog = vi.hoisted(() => vi.fn(() => posthog));

vi.mock("../../app/lib/posthog", () => ({ startPostHog }));

import {
  loadedPageEvents,
  lookupOutcome,
  pagePerformance,
  routeOf,
  searchInput,
  selectionEvents,
  selectionOf,
  setDashboardShown,
  startAnalytics,
  track,
} from "../../app/lib/analytics";
import type { PlayerLookup, PlayerPage, RefreshStatus } from "../../app/lib/contracts";
import { newestPlayer, playerLookupView } from "../../app/lib/player-lookup-text";
import { loadAnalyticsSettings } from "../../app/server/config.server";

const TOKEN = `phc_${"A1b2C3d4E5".repeat(4)}`;

describe("visitor counting settings", () => {
  it.each([{}, { CLASHLENS_POSTHOG_TOKEN: "phx_personal_key" }])(
    "stays off unless a project token is set: %o",
    (env) => {
      expect(loadAnalyticsSettings(env)).toBeNull();
    },
  );

  it("reads the token from the environment", () => {
    expect(loadAnalyticsSettings({ CLASHLENS_POSTHOG_TOKEN: ` ${TOKEN} ` })).toEqual({
      token: TOKEN,
    });
  });
});

describe("what leaves the browser", () => {
  it("replaces player tags, names and IDs in page addresses", () => {
    expect(routeOf("/players/%232PP")).toEqual({
      route: "player",
      path: "/players/:tag",
    });
    expect(routeOf("/users/someone").path).toBe("/users/:username");
    expect(routeOf("/account/watchlists/7c1a").path).toBe("/account/watchlists/:group");
    expect(routeOf("/account/watchlists/add/2PP").path).toBe(
      "/account/watchlists/add/:tag",
    );
    expect(routeOf("/crews/join/SECRETCODE").path).toBe("/crews/join/:code");
    expect(routeOf("/crews/new").route).toBe("crew_new");
    expect(routeOf("/")).toEqual({ route: "home", path: "/" });
    expect(routeOf("/", true)).toEqual({ route: "dashboard", path: "/" });
    expect(routeOf("/players/%232PP", true).route).toBe("player");
    expect(routeOf("/typed/by/someone")).toEqual({ route: "other", path: "/other" });
  });

  it("names / as the Dashboard while it shows the signed-in Dashboard, else home", async () => {
    vi.stubGlobal("window", {
      localStorage: { getItem: () => "accepted" },
      location: { origin: "https://clashlens.app", pathname: "/" },
    });
    try {
      startAnalytics({ token: TOKEN });
      await vi.waitFor(() => expect(startPostHog).toHaveBeenCalledWith(TOKEN));
      track("$pageview", { signed_in: false });
      setDashboardShown(true);
      track("$pageview", { signed_in: true });
      track("ui_error", { kind: "error" });
      track("$pageview", { signed_in: true }, "/players/%232PP");
      setDashboardShown(false);
      track("$pageview", { signed_in: false });
      expect(
        posthog.capture.mock.calls.map(([event, properties]) => [
          event,
          properties.route,
          properties.$pathname,
        ]),
      ).toEqual([
        ["$pageview", "home", "/"],
        ["$pageview", "dashboard", "/"],
        ["ui_error", "dashboard", "/"],
        ["$pageview", "player", "/players/:tag"],
        ["$pageview", "home", "/"],
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("sends only listed events with their listed, plain labels", () => {
    vi.stubGlobal("window", {
      localStorage: { getItem: () => "accepted" },
      location: {
        origin: "https://clashlens.app",
        pathname: "/players/%232PP",
        href: "https://clashlens.app/players/%232PP?season=1&q=Bob#top",
      },
    });
    posthog.capture.mockClear();
    try {
      for (const event of ["$opt_in", "$autocapture", "$pageleave", "sign_in_step"]) {
        track(event);
      }
      track("search_submitted", {
        source: "home",
        input: "Bob the Clasher",
        title: "bob",
        $browser: "chrome",
      });
      expect(posthog.capture.mock.calls).toEqual([
        [
          "search_submitted",
          {
            route: "player",
            $current_url: "https://clashlens.app/players/:tag",
            $pathname: "/players/:tag",
            source: "home",
          },
        ],
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("describes what was searched for, never the words", () => {
    expect(searchInput("#2pp")).toBe("tag");
    expect(searchInput("@someone")).toBe("name");
    expect(searchInput("Bob the Builder")).toBe("name");
  });
});

describe("events read from what a page shows", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-10-12T06:00:00Z") });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  // A saved Reset board was made at the Reset that ended its day.
  const seasonStartAt = Date.parse("2026-09-22T05:00:00Z");
  const board = (view: "live" | "daily", page: number, day?: number) => {
    const resetAt = day
      ? new Date(seasonStartAt + day * 86_400_000)
          .toISOString()
          .replace(".000Z", "+00:00")
      : null;
    return {
      leaderboard: {
        view,
        page,
        generatedAt: resetAt ?? "2026-10-12T06:00:00+00:00",
        daily: day
          ? {
              officialSeasonId: "1790000000",
              dayNumber: day,
              resetAt,
              seasonStartAt: "2026-09-22T05:00:00+00:00",
              seasonEndAt: "2026-10-20T05:00:00+00:00",
            }
          : null,
      },
    };
  };
  const rankings = (before: object, after: object) =>
    selectionEvents(
      "rankings",
      selectionOf("routes/tracked-leaderboard", before),
      selectionOf("routes/tracked-leaderboard", after)!,
    );

  it("names the Rankings controls that changed, with the shown day and Season", () => {
    expect(rankings(board("live", 1), board("daily", 3, 12))).toEqual([
      {
        event: "rankings_changed",
        properties: {
          changed: "view+page+day+season",
          view: "reset",
          page: "later",
          day: "12",
          season: "current",
        },
      },
    ]);
    expect(rankings(board("daily", 1, 12), board("daily", 1, 11))).toEqual([
      {
        event: "rankings_changed",
        properties: {
          changed: "day",
          view: "reset",
          page: "first",
          day: "11",
          season: "current",
        },
      },
    ]);
    // A search or a reload of the same board changes nothing shown.
    expect(rankings(board("live", 1), board("live", 1))).toEqual([]);
  });

  it("calls a Reset board the previous Season once its Season has ended", () => {
    const day = board("daily", 1, 12);
    expect(day.leaderboard.generatedAt).toBe("2026-10-04T05:00:00+00:00");
    expect(selectionOf("routes/tracked-leaderboard", day)?.labels.season).toBe("current");
    vi.setSystemTime(new Date("2026-10-21T00:00:00Z"));
    expect(selectionOf("routes/tracked-leaderboard", day)?.labels.season).toBe(
      "previous",
    );
  });

  const armies = (selection: object, extra: object = {}) => ({
    analytics: {
      selection: {
        category: "army-types",
        population: "top-100",
        sort: "usage-rate",
        ...selection,
      },
    },
    historicalSummary: false,
    requestedSeason: "current",
    ...extra,
  });

  it("names the Armies controls that changed, with the shown labels only", () => {
    expect(
      selectionEvents(
        "armies",
        selectionOf("routes/army-analytics", armies({})),
        selectionOf(
          "routes/army-analytics",
          armies({ category: "cc-troops", population: "top-1000" }),
        )!,
      ),
    ).toEqual([
      {
        event: "armies_changed",
        properties: {
          changed: "category+population",
          category: "cc-troops",
          population: "top",
          season: "current",
          sort: "usage-rate",
        },
      },
    ]);
    expect(
      selectionOf(
        "routes/army-analytics",
        armies(
          { category: "troops", population: "top-100", sort: "alice" },
          { historicalSummary: true, requestedSeason: "1785714000" },
        ),
      )?.labels,
    ).toEqual({
      category: "troops",
      population: "all",
      season: "historical",
      sort: "other",
    });
    // Player groups and sorts the page no longer offers are not named.
    expect(
      selectionOf(
        "routes/army-analytics",
        armies({ population: "band-1-100", sort: "zero-star-rate" }),
      )?.labels,
    ).toMatchObject({ population: "other", sort: "other" });
    // A selection the page refused shows no results, so nothing changed.
    expect(selectionOf("routes/army-analytics", { analytics: null })).toBeNull();
  });

  it("counts a player's Season change but not a day change", () => {
    const player = (selectedSeason: string | null) =>
      selectionOf("routes/player", { requestedTag: "#2PP", selectedSeason });
    expect(selectionEvents("player", player(null), player("1785714000")!)).toEqual([
      {
        event: "player_detail_changed",
        properties: { action: "season", season: "historical" },
      },
    ]);
    expect(selectionEvents("player", player(null), player(null)!)).toEqual([]);
  });

  it("counts opening a group comparison and changing its settings", () => {
    const group = (days: number, sort: string) =>
      selectionOf("routes/account.groups.$groupId", { comparison: {}, days, sort });
    expect(selectionEvents("group_comparison", null, group(7, "trophies")!)).toEqual([
      { event: "group_used", properties: { action: "compare" } },
    ]);
    expect(
      selectionEvents("group_comparison", group(7, "trophies"), group(14, "net")!),
    ).toEqual([
      { event: "group_used", properties: { action: "change-days" } },
      { event: "group_used", properties: { action: "change-sort" } },
    ]);
  });
});

describe("events read from what a page loaded", () => {
  it("buckets search results without the query", () => {
    expect(
      loadedPageEvents("routes/search", {
        query: "bob",
        search: { results: [{}, {}], users: [{}] },
      }),
    ).toEqual([
      {
        event: "search_results_shown",
        properties: { source: "home", results: "many", kind: "both" },
      },
    ]);
    expect(loadedPageEvents("routes/search", { query: "", search: null })).toEqual([]);
    expect(
      loadedPageEvents("routes/tracked-leaderboard", {
        query: "zzz",
        search: { results: [] },
      }),
    ).toEqual([
      {
        event: "search_results_shown",
        properties: { source: "rankings", results: "zero" },
      },
    ]);
  });

  it("reports the player lookup outcome from what the page shows on its visit", () => {
    const saved = { tag: "#2PP", trackingState: "tracking" } as PlayerPage;
    // The page's own state: its newest player, latest lookup and whether this
    // visit has already explained missing results.
    const state = (
      player: PlayerPage | null,
      value: string | null,
      {
        reason = undefined as string | undefined,
        explained = false,
        tag = "#2PP" as string | null,
      } = {},
    ) => {
      const lookup = value
        ? ({ tag: "#2PP", state: value, reason } as PlayerLookup)
        : null;
      const view = playerLookupView(player, lookup, explained);
      return lookupOutcome(tag, view.trackedPlayer, view.lookup);
    };
    expect(state(saved, null)).toBe("available");
    expect(state(saved, "tracking")).toBe("available");
    // Saved results are hidden when the latest lookup found no player.
    expect(state(saved, "not_found")).toBe("not-found");
    expect(state(null, "not_in_legend")).toBe("not-found");
    expect(state(null, "checking")).toBe("checking");
    expect(state(null, "tracking")).toBe("checking");
    expect(
      state(saved, "tracking", { reason: "no_legend_battles", explained: true }),
    ).toBe("checking");
    // An explained visit keeps saved results hidden when a later read fails.
    expect(state(saved, null, { explained: true })).toBe("failed");
    expect(state(null, "uncertain")).toBe("checking");
    expect(state(null, "failed")).toBe("failed");
    expect(state(null, "unknown")).toBe("failed");
    expect(state(null, null)).toBe("failed");
    expect(state(null, null, { tag: null })).toBe("invalid");
    // A refresh the page finished shows its player.
    const refreshed = { tag: "#2PP", state: "complete", player: saved } as RefreshStatus;
    expect(
      state(newestPlayer(refreshed, { requestedTag: "#2PP", player: null }), null),
    ).toBe("available");
  });
});

describe("page load timing", () => {
  const timing = {
    responseStart: 420,
    loadEventEnd: 2400,
  } as PerformanceNavigationTiming;

  it("sends one load in ten as coarse steps", () => {
    expect(pagePerformance(timing, 0.05)).toEqual({
      event: "page_performance",
      properties: { response: "under-1s", load: "1-3s" },
    });
    expect(pagePerformance(timing, 0.5)).toBeNull();
    expect(pagePerformance({ ...timing, loadEventEnd: 0 }, 0.05)).toBeNull();
  });
});

describe("loading PostHog after Accept", () => {
  it("sends events tracked before it loads, in order, then each at once", async () => {
    vi.resetModules();
    posthog.capture.mockClear();
    let saved: string | null = null;
    vi.stubGlobal("window", {
      localStorage: { getItem: () => saved },
      location: { origin: "https://clashlens.app", pathname: "/" },
    });
    try {
      const analytics = await import("../../app/lib/analytics");
      expect(analytics.consentStage()).toBe("undecided");
      analytics.track("$pageview", { signed_in: false });
      saved = "accepted";
      expect(analytics.consentStage()).toBe("accepted");
      analytics.reopenAnalyticsChoice();
      expect(analytics.consentStage()).toBe("reopened");
      expect(analytics.askingForChoice()).toBe(true);
      analytics.track("ui_error", { kind: "error" });
      analytics.startAnalytics({ token: TOKEN });
      analytics.track("$pageview", { signed_in: true });
      await vi.waitFor(() => expect(posthog.capture).toHaveBeenCalledTimes(2));
      analytics.track("$pageview", { signed_in: false });
      expect(posthog.capture.mock.calls.map(([event]) => event)).toEqual([
        "ui_error",
        "$pageview",
        "$pageview",
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([null, "declined"])(
    "deletes what PostHog saved here when the choice is %s",
    async (choice) => {
      vi.resetModules();
      const saved = (entries: Record<string, string>) =>
        Object.defineProperties(entries, {
          getItem: { value: () => choice },
          removeItem: { value: (key: string) => delete entries[key] },
        });
      const localStorage = saved({
        [`ph_${TOKEN}_posthog`]: "{}",
        [`__ph_opt_in_out_${TOKEN}`]: "1",
        other: "kept",
      });
      const sessionStorage = saved({ [`ph_${TOKEN}_window_id`]: "{}" });
      vi.stubGlobal("window", {
        localStorage,
        sessionStorage,
        addEventListener: vi.fn(),
      });
      try {
        const analytics = await import("../../app/lib/analytics");
        analytics.onAnalyticsChoiceChange(() => {});
        expect(Object.keys(localStorage)).toEqual(["other"]);
        expect(Object.keys(sessionStorage)).toEqual([]);
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  it("hears of a Decline made while this page was in the back-forward cache", async () => {
    vi.resetModules();
    let choice = "accepted";
    const back: Array<(event: { persisted: boolean }) => void> = [];
    vi.stubGlobal("window", {
      localStorage: { getItem: () => choice },
      addEventListener: (type: string, listener: (typeof back)[number]) => {
        if (type === "pageshow") back.push(listener);
      },
    });
    try {
      const analytics = await import("../../app/lib/analytics");
      const heard = vi.fn();
      analytics.onAnalyticsChoiceChange(heard);
      back.forEach((listener) => listener({ persisted: true }));
      expect(heard).not.toHaveBeenCalled();
      choice = "declined";
      back.forEach((listener) => listener({ persisted: true }));
      expect(heard).toHaveBeenCalledOnce();
      expect(analytics.analyticsWithdrawals()).toBe(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each(["this tab", "another tab"])(
    "never sends events tracked before a Decline in %s, even after Accept again",
    async (where) => {
      vi.resetModules();
      posthog.capture.mockClear();
      let saved: string | null = null;
      let otherTab: (event: { key: string; newValue: string }) => void = () => {};
      vi.stubGlobal("window", {
        localStorage: {
          getItem: () => saved,
          setItem: (_key: string, value: string) => {
            saved = value;
          },
        },
        location: { origin: "https://clashlens.app", pathname: "/" },
        addEventListener: (_type: string, listener: typeof otherTab) => {
          otherTab = listener;
        },
      });
      const analytics = await import("../../app/lib/analytics");
      const choose = (choice: "accepted" | "declined") => {
        if (where === "this tab") return analytics.setAnalyticsChoice(choice);
        saved = choice;
        otherTab({ key: analytics.ANALYTICS_CHOICE_KEY, newValue: choice });
      };
      try {
        analytics.onAnalyticsChoiceChange(() => {});
        analytics.setAnalyticsChoice("accepted");
        analytics.startAnalytics({ token: TOKEN });
        analytics.track("ui_error", { kind: "error" });
        // Still loading: Decline, then Accept again.
        choose("declined");
        choose("accepted");
        analytics.track("$pageview", { signed_in: true });
        await vi.waitFor(() => expect(posthog.capture).toHaveBeenCalled());
        expect(posthog.capture.mock.calls.map(([event]) => event)).toEqual(["$pageview"]);
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );
});
