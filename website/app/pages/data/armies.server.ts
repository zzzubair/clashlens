import type { ArmySeason } from "../../services/army-analytics.server";
import { data, redirect, type LoaderFunctionArgs } from "react-router";
import {
  getArmyAnalytics,
  getArmySeasons,
  getArmySeasonSummary,
  NoCompletedLegendDaysError,
} from "../../services/army-analytics.server";
import { PythonApiError } from "../../services/python-response.server";
import { publicPageMeta } from "../../lib/blog";
import type { WebsiteErrorResponse } from "../../lib/contracts";
import type { Route } from "../+types/armies";

// Filters change the view, not the page, so every view shares one address.
export function meta({ matches }: Route.MetaArgs) {
  return publicPageMeta(matches, {
    path: "/analytics/armies",
    title: "Legend League army analytics",
    description: "Compare usage and battle results across tracked Legend League armies.",
  });
}

export async function loader({ request }: LoaderFunctionArgs) {
  const source = new URL(request.url).searchParams;
  const recentAvailable =
    import.meta.env.DEV || process.env.CLASHLENS_ARMY_PREVIEW === "true";
  if ((source.get("category") ?? "troops") === "troops" && source.get("cc") === "1") {
    source.set("category", "cc-troops");
  }
  const season = source.get("season") ?? "current";
  // Armies show first, attacks only.
  const category = source.get("category") ?? "army-types";
  // Players are a leaderboard top only, Top 1,000 unless the link names another.
  const population = topPlayers.some(
    (count) => source.get("population") === `top-${count}`,
  )
    ? source.get("population")!
    : "top-1000";
  if (
    recentAvailable &&
    source.get("saved") !== "1" &&
    source.get("category") !== "army-types" &&
    (source.get("recent") === "1" ||
      source.has("sample") ||
      (!source.has("season") && category !== "army-types"))
  ) {
    if (source.get("sample") === "1") {
      for (const key of ["sample", "season", "start_day", "end_day"]) source.delete(key);
      source.set("recent", "1");
      return redirect(`?${source}`);
    }
    const { recentArmyAnalytics } = await import("../../services/army-preview.server");
    const recent = source.has("sample") ? null : recentArmyAnalytics(source);
    if (recent === null) {
      return data(
        {
          recentAvailable,
          analytics: null,
          error: {
            error: {
              code: "invalid_input",
              message: "Check the army analytics selection.",
            },
          } satisfies WebsiteErrorResponse,
          seasonEmpty: null,
          historicalSummary: false,
          requestedSeason: "current",
          pastSeasons: [] as ArmySeason[],
        },
        { status: 422 },
      );
    }
    return {
      ...recent,
      recentAvailable,
      error: null,
      seasonEmpty: null,
      historicalSummary: false,
      requestedSeason: "current",
      pastSeasons: [] as ArmySeason[],
    };
  }
  // Attacks only, over the whole Season: the API's defaults are the attack
  // view and every finished Legend day from Day 1.
  const sort = source.get("sort") ?? "usage-rate";
  let pastSeasonsRead: Promise<ArmySeason[]> = Promise.resolve([]);
  try {
    pastSeasonsRead = armySeasons();
    if (season !== "current") {
      const summaryQuery = new URLSearchParams({ category, sort });
      // A past Season's Armies keep the Top N of each day's board.
      if (category === "army-types") summaryQuery.set("population", population);
      if (source.has("offset")) summaryQuery.set("offset", source.get("offset")!);
      const analytics = await getArmySeasonSummary(season, summaryQuery).catch(
        (cause: { status?: unknown }) => {
          if (category === "army-types" && cause.status === 404) return null;
          throw cause;
        },
      );
      if (analytics === null) {
        return data(
          {
            recentAvailable,
            analytics: null,
            error: {
              error: {
                code: "unavailable",
                message: "No army types saved for this season.",
              },
            } satisfies WebsiteErrorResponse,
            selectionUnavailable: true,
            armiesNotAvailable: true,
            seasonEmpty: null,
            historicalSummary: true,
            requestedSeason: season,
            pastSeasons: await pastSeasonsRead,
          },
          { status: 404 },
        );
      }
      return {
        recentAvailable,
        analytics,
        error: null,
        seasonEmpty: null,
        historicalSummary: true,
        requestedSeason: season,
        pastSeasons: await pastSeasonsRead,
      };
    }
    const query = new URLSearchParams({
      season,
      population,
      category,
      sort,
    });
    return {
      recentAvailable,
      analytics: await getArmyAnalytics(query),
      error: null,
      seasonEmpty: null,
      historicalSummary: false,
      requestedSeason: season,
      pastSeasons: await pastSeasonsRead,
    };
  } catch (cause) {
    const pastSeasons = await pastSeasonsRead;
    if (cause instanceof NoCompletedLegendDaysError) {
      // The current season has no completed Legend day; show the agreed empty
      // state and link to the previous season instead of serving its data.
      return data(
        {
          recentAvailable,
          analytics: null,
          error: null,
          seasonEmpty: { previousSeasonId: cause.previousSeasonId },
          historicalSummary: false,
          requestedSeason: season,
          pastSeasons,
        },
        { status: 404 },
      );
    }
    const { safeWebsiteError } = await import("../../server/errors.server");
    const pythonError = cause as { status?: unknown; payload?: unknown };
    if (
      (pythonError.status === 404 || pythonError.status === 422) &&
      typeof pythonError.status === "number"
    ) {
      const payload = pythonError.payload;
      const payloadError =
        typeof payload === "object" && payload !== null
          ? (payload as { error?: unknown }).error
          : undefined;
      const error: WebsiteErrorResponse =
        payloadError === "invalid_army_analytics_selection" ||
        payloadError === "invalid_request"
          ? {
              error: {
                code: "invalid_input",
                message: "Check the army analytics selection.",
              },
            }
          : payloadError === "army_types_preparing"
            ? {
                error: {
                  code: "unavailable",
                  message:
                    "We’re sorting every saved army into its type. Back in a few minutes; Unit usage works now.",
                },
              }
            : payloadError === "army_analytics_unavailable"
              ? {
                  error: {
                    code: "unavailable",
                    message:
                      "Army analytics are unavailable for the selected Legend days.",
                  },
                }
              : safeWebsiteError(cause);
      if (
        typeof payload === "object" &&
        payload !== null &&
        Array.isArray((payload as { affected_days?: unknown }).affected_days) &&
        (payload as { affected_days: unknown[] }).affected_days.every((day) =>
          Number.isSafeInteger(day),
        )
      ) {
        error.error.affectedDays = (payload as { affected_days: number[] }).affected_days;
      }
      return data(
        {
          recentAvailable,
          analytics: null,
          error,
          selectionUnavailable:
            payloadError === "army_analytics_unavailable" ||
            payloadError === "army_types_preparing",
          armyTypesPreparing: payloadError === "army_types_preparing",
          seasonEmpty: null,
          historicalSummary: season !== "current",
          requestedSeason: season,
          pastSeasons,
        },
        { status: pythonError.status },
      );
    }
    const timedOut =
      season === "current" &&
      cause instanceof PythonApiError &&
      (cause.payload as { error?: unknown } | null)?.error === "timeout";
    return {
      recentAvailable,
      analytics: null,
      error: timedOut
        ? ({
            error: {
              code: "unavailable",
              message:
                "This player group took too long to load right now. Try a smaller group.",
            },
          } satisfies WebsiteErrorResponse)
        : safeWebsiteError(cause),
      seasonEmpty: null,
      historicalSummary: false,
      requestedSeason: season,
      pastSeasons,
    };
  }
}

// The list only adds finished Seasons to the picker, so the page still works
// without it.
async function armySeasons() {
  try {
    return await getArmySeasons();
  } catch {
    return [];
  }
}

const topPlayers = [5, 10, 20, 50, 100, 200, 300, 500, 1000, 2000, 5000, 10000];
