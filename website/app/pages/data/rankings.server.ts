import { data, redirect, type LoaderFunctionArgs } from "react-router";
import { searchLeaderboard } from "../../services/leaderboard-search.server";
import { getTrackedLeaderboard } from "../../services/leaderboard.server";
import { getPublicUser } from "../../services/public-user.server";
import { RANKINGS_PAGE_SIZE } from "../../components/LeaderboardShared";
import type { SnapshotSelector, WebsiteErrorResponse } from "../../lib/contracts";
import { normalizePlayerTag } from "../../lib/player-tag";
import { MAX_SEARCH_QUERY_LENGTH } from "../../lib/validation";

const PAGE_SIZE = RANKINGS_PAGE_SIZE;

function leaderboardUrl(
  view: "live" | "daily",
  page: number,
  selector?: SnapshotSelector,
) {
  const query = new URLSearchParams({ view });
  if (view === "daily" && selector) {
    query.set("season", selector.officialSeasonId);
    query.set("day", String(selector.dayNumber));
  }
  query.set("page", String(page));
  return `/leaderboards/tracked?${query.toString()}`;
}

function playerRankUrl(tag: string, rank: number) {
  return `${leaderboardUrl("live", Math.ceil(rank / PAGE_SIZE))}&player=${encodeURIComponent(tag)}`;
}

/**
 * The signed-in Clasher's own place on the Live board, for Jump to me: the
 * linked player their dashboard leads with, the first one being tracked, or
 * else the first. Anyone signed out, or a player off the board, gets none,
 * and a failed read never stops the board.
 */
async function myPlace(request: Request): Promise<{ tag: string; rank: number } | null> {
  try {
    const { getWebsiteConfig } = await import("../../server/config.server");
    const { readLoginIdentity } = await import("../../server/actions.server");
    const identity = await readLoginIdentity(request, getWebsiteConfig());
    if (identity === null) return null;
    const { createPythonClient } = await import("../../services/python.server");
    const client = createPythonClient(identity);
    const { username } = await client.getAccount();
    const players = (await getPublicUser(username)).verifiedPlayers;
    const lead = players.find((player) => player.state === "tracking") ?? players[0];
    return lead?.rank ? { tag: lead.tag, rank: lead.rank } : null;
  } catch {
    return null;
  }
}

export async function loader({ request }: LoaderFunctionArgs) {
  const url = new URL(request.url);
  const viewValue = url.searchParams.get("view");
  if (viewValue === null) throw redirect(leaderboardUrl("live", 1));
  if (viewValue !== "live" && viewValue !== "daily")
    throw new Response(null, { status: 422 });
  const season = url.searchParams.get("season");
  const dayValue = url.searchParams.get("day");
  if (viewValue === "live" && (season !== null || dayValue !== null))
    throw new Response(null, { status: 422 });
  if (viewValue === "daily" && (season === null) !== (dayValue === null))
    throw new Response(null, { status: 422 });
  let selector: SnapshotSelector | undefined;
  if (season !== null && dayValue !== null) {
    if (!season || !/^(?:[1-9]|1[0-9]|2[0-8])$/.test(dayValue))
      throw new Response(null, { status: 422 });
    selector = { officialSeasonId: season, dayNumber: Number(dayValue) };
  }
  // Go to rank: the page holding that rank, with its row picked.
  const rankValue = url.searchParams.get("rank");
  const focusRank = rankValue === null ? null : Number(rankValue);
  if (rankValue !== null) {
    if (!/^[1-9][0-9]{0,8}$/.test(rankValue)) throw new Response(null, { status: 422 });
    const rankPage = Math.ceil(Number(rankValue) / PAGE_SIZE);
    if (url.searchParams.get("page") !== String(rankPage))
      throw redirect(
        `${leaderboardUrl(viewValue, rankPage, selector)}&rank=${rankValue}`,
      );
  }
  const pageValue = url.searchParams.get("page");
  if (pageValue === null) throw redirect(leaderboardUrl(viewValue, 1, selector));
  if (!/^[1-9][0-9]*$/.test(pageValue)) throw new Response(null, { status: 422 });
  const page = Number(pageValue);
  if (!Number.isSafeInteger(page) || !Number.isSafeInteger((page - 1) * PAGE_SIZE))
    throw new Response(null, { status: 422 });
  const query = (url.searchParams.get("q") ?? "").trim();
  // The Live search also goes to a rank: a plain number such as 130 or 1,250
  // is a rank; "#130" stays a player tag.
  const typedRank = query.replace(/[,\s]/g, "");
  if (viewValue === "live" && /^[1-9][0-9]{0,8}$/.test(typedRank))
    throw redirect(
      `${leaderboardUrl("live", Math.ceil(Number(typedRank) / PAGE_SIZE))}&rank=${typedRank}`,
    );
  const player = url.searchParams.get("player");
  const focusTag = player === null ? null : normalizePlayerTag(player);
  if (
    query.length > MAX_SEARCH_QUERY_LENGTH ||
    (player !== null && !focusTag) ||
    (viewValue === "daily" && (query || player !== null)) ||
    (focusRank !== null && (query || player !== null))
  )
    throw new Response(null, { status: 422 });
  const me = viewValue === "live" ? myPlace(request) : Promise.resolve(null);
  try {
    // The board and the search start together. An exact tag still redirects
    // first, leaving the board unread, and a failed search is still the error.
    const boardRead = getTrackedLeaderboard(
      PAGE_SIZE,
      viewValue,
      (page - 1) * PAGE_SIZE,
      selector,
      focusTag ?? undefined,
    );
    boardRead.catch(() => undefined);
    const search = query ? await searchLeaderboard(query) : null;
    if (search?.exactTag)
      throw redirect(playerRankUrl(search.exactTag, search.results[0].rank));
    const leaderboard = await boardRead;
    return {
      leaderboard,
      error: null,
      pageUnavailableUrl: null,
      // The newest Daily board, read without a Season and day: the page shows
      // it at once and then names its Season and day in the address.
      latestDailyUrl:
        viewValue === "daily" && !selector && leaderboard.daily
          ? leaderboardUrl("daily", page, leaderboard.daily)
          : null,
      view: viewValue,
      query,
      search,
      focusTag,
      focusRank,
      me: await me,
    } as const;
  } catch (cause) {
    const { PythonApiError } = await import("../../services/python-response.server");
    if (focusTag && cause instanceof PythonApiError && cause.status === 404) {
      const missing: WebsiteErrorResponse = {
        error: {
          code: "missing",
          message:
            "That player is no longer on the Live Leaderboard. Search again to find another player.",
        },
      };
      return {
        leaderboard: await getTrackedLeaderboard(PAGE_SIZE, "live"),
        error: missing,
        pageUnavailableUrl: null,
        latestDailyUrl: null,
        view: viewValue,
        query,
        search: null,
        focusTag: null,
        focusRank: null,
        me: await me,
      } as const;
    }
    if (cause instanceof PythonApiError && cause.status === 404 && page > 1)
      return data(
        {
          leaderboard: null,
          error: null,
          pageUnavailableUrl: leaderboardUrl(viewValue, 1, selector),
          latestDailyUrl: null,
          view: viewValue,
          query,
          search: null,
          focusTag: null,
          // A rank asked for past the board's end says so.
          focusRank,
          me: null,
        } as const,
        { status: 404 },
      );
    if (cause instanceof PythonApiError && (cause.status === 404 || cause.status === 422))
      throw new Response(null, { status: cause.status });
    if (cause instanceof Response) throw cause;
    const { safeWebsiteError } = await import("../../server/errors.server");
    return {
      leaderboard: null,
      error: safeWebsiteError(cause),
      pageUnavailableUrl: null,
      latestDailyUrl: null,
      view: viewValue,
      query,
      search: null,
      focusTag: null,
      focusRank: null,
      me: null,
    } as const;
  }
}
