import { redirect, type LoaderFunctionArgs } from "react-router";
import { getTrackedLeaderboard } from "../../services/leaderboard.server";
import {
  getPlayer,
  getPlayerSeason,
  getPlayerSeasons,
  getRefreshStatus,
} from "../../services/players.server";
import { type LiveRankRead } from "../../components/PlayerHeading";
import type {
  HistoricalSeasonSummary,
  PastSeasonFinish,
  PlayerLookup,
  PlayerPage,
  RefreshStatus,
  SummarizedSeasonRef,
  WebsiteErrorResponse,
} from "../../lib/contracts";
import type { PlayerCrew } from "../../lib/crew-contracts";
import { seasonForDay } from "../../lib/player-lookup-text";
import { canonicalPlayerPath, normalizePlayerTag } from "../../lib/player-tag";
import type { LiveClan } from "../../services/live-clan.server";

export interface PlayerLoaderData {
  requestedTag: string | null;
  player: PlayerPage | null;
  error: WebsiteErrorResponse | null;
  refreshStatus: RefreshStatus | null;
  refreshError: WebsiteErrorResponse | null;
  noJsIdempotencyKey: string;
  seasons: SummarizedSeasonRef[];
  seasonsError?: WebsiteErrorResponse | null;
  selectedSeason: string | null;
  historical: HistoricalSeasonSummary | null;
  historicalError: WebsiteErrorResponse | null;
  lookup: PlayerLookup | null;
  lookupError: WebsiteErrorResponse | null;
  // Streams in after the page; null when the history response is unavailable.
  pastSeasons?: Promise<PastSeasonFinish[] | null>;
  // Streams in after the page; null when the game gave no answer.
  liveClan?: Promise<LiveClan | null>;
  // Null when the crews answer is unavailable or arrives after the other reads.
  crews?: PlayerCrew[] | null;
  // Streams in after the page: the player's place on the live Leaderboard,
  // null when the board doesn't hold them or can't be read.
  liveRank?: Promise<LiveRankRead | null>;
  // The site's public address, for absolute links in link previews.
  origin?: string;
}

export async function loader({
  request,
  params,
  context,
}: LoaderFunctionArgs): Promise<PlayerLoaderData> {
  const noJsIdempotencyKey = globalThis.crypto.randomUUID();
  const rawTag = params.tag ?? "";
  const normalizedTag = normalizePlayerTag(rawTag);
  if (normalizedTag === null) {
    return {
      requestedTag: null,
      player: null,
      error: {
        error: {
          code: "invalid_input",
          message: "The submitted player tag is not valid.",
        },
      },
      refreshStatus: null,
      refreshError: null,
      noJsIdempotencyKey,
      seasons: [],
      seasonsError: null,
      selectedSeason: null,
      historical: null,
      historicalError: null,
      lookup: null,
      lookupError: null,
    };
  }
  const canonicalPath = canonicalPlayerPath(normalizedTag);
  const url = new URL(request.url);
  // React Router keeps its single-fetch suffix in loader request URLs.
  if (url.pathname.replace(/\.data$/, "") !== canonicalPath) {
    throw redirect(`${canonicalPath}${url.search}`, {
      status: 301,
      headers: { "Cache-Control": "no-store" },
    });
  }

  const selectedSeason = readSeasonParam(url.searchParams.get("season"));
  const workId = url.searchParams.get("refresh");
  const validWorkId = workId && /^[A-Za-z0-9_-]{1,128}$/.test(workId);
  const lookupClient = import("../../services/player-lookup.server");
  const pastSeasons = import("../../services/past-seasons.server")
    .then((api) => api.getPastSeasons(normalizedTag))
    .catch(() => null);
  const liveClan = Promise.all([
    import("../../services/live-clan.server"),
    import("../../server/client-address.server"),
  ])
    .then(([api, { clientAddressContext }]) =>
      api.getLiveClan(context?.get(clientAddressContext), normalizedTag),
    )
    .catch(() => null);
  // The player's live place and their place on the last Reset's Daily board,
  // as Rankings shows them; nothing when the board can't be read.
  const liveRank = getTrackedLeaderboard(1, "live", 0, undefined, normalizedTag)
    .then((board) => {
      const entry = board.entries.find((row) => row.tag === normalizedTag);
      return entry ? { now: entry.rank, atReset: entry.resetRank } : null;
    })
    .catch(() => null);
  const crews = import("../../services/crews.server")
    .then((api) => api.getPlayerCrews(normalizedTag))
    .catch(() => null);
  const origin = import("../../server/blog.server").then(({ blogOrigin }) =>
    blogOrigin(request),
  );
  const [playerResult, seasonsResult, historicalResult, refreshResult, lookupResult] =
    await Promise.allSettled([
      getPlayer(normalizedTag),
      getPlayerSeasons(normalizedTag),
      selectedSeason === null
        ? Promise.resolve(null)
        : getPlayerSeason(normalizedTag, selectedSeason),
      validWorkId ? getRefreshStatus(workId, normalizedTag) : Promise.resolve(null),
      lookupClient.then(async (api) => {
        let lookup = await api.getPlayerLookup(normalizedTag);
        let error: WebsiteErrorResponse | null = null;
        if (
          lookup?.state === "unknown" ||
          (url.searchParams.has("retry") &&
            ["failed", "not_found"].includes(lookup?.state ?? ""))
        ) {
          try {
            const { clientAddressContext } =
              await import("../../server/client-address.server");
            lookup = await api.startPlayerLookup(
              context?.get(clientAddressContext),
              normalizedTag,
            );
          } catch (cause) {
            error = await safeError(cause);
          }
        }
        return { lookup, error };
      }),
    ]);
  const lookup = lookupResult.status === "fulfilled" ? lookupResult.value.lookup : null;
  const lookupError =
    lookupResult.status === "fulfilled"
      ? lookupResult.value.error
      : await safeError(lookupResult.reason);
  if (url.searchParams.has("retry") && lookupError === null) {
    url.searchParams.delete("retry");
    throw redirect(`${canonicalPath}${url.search}`, {
      headers: { "Cache-Control": "no-store" },
    });
  }
  const player = playerResult.status === "fulfilled" ? playerResult.value : null;
  const error =
    playerResult.status === "rejected" ? await safeError(playerResult.reason) : null;
  const seasons = seasonsResult.status === "fulfilled" ? seasonsResult.value : [];
  const seasonsError =
    seasonsResult.status === "rejected" ? await safeError(seasonsResult.reason) : null;
  // A day link from an ended Season opens that Season at the day. The address
  // stays as linked: a redirect would drop a #battle- part the server never sees.
  const day = url.searchParams.get("day") ?? "";
  const daySeason =
    selectedSeason === null && /^\d{4}-\d{2}-\d{2}$/.test(day)
      ? seasonForDay(seasons, day)
      : null;
  const [seasonResult] =
    daySeason === null
      ? [historicalResult]
      : await Promise.allSettled([getPlayerSeason(normalizedTag, daySeason)]);
  const historical = seasonResult.status === "fulfilled" ? seasonResult.value : null;
  const historicalError =
    seasonResult.status === "rejected" ? await safeError(seasonResult.reason) : null;
  const refreshStatus = refreshResult.status === "fulfilled" ? refreshResult.value : null;
  const refreshError =
    workId && !validWorkId
      ? await safeError({ status: 400, payload: { error: "invalid_input" } })
      : refreshResult.status === "rejected"
        ? await safeError(refreshResult.reason)
        : null;
  return {
    requestedTag: normalizedTag,
    player,
    error,
    refreshStatus,
    refreshError,
    noJsIdempotencyKey,
    seasons,
    seasonsError,
    selectedSeason: selectedSeason ?? daySeason,
    historical,
    historicalError,
    lookup,
    lookupError,
    pastSeasons,
    liveClan,
    liveRank,
    crews: await Promise.race([crews, null]),
    origin: await origin,
  };
}

function readSeasonParam(value: string | null): string | null {
  if (value === null || value.length === 0 || value.length > 128) return null;
  return value;
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

async function safeError(cause: unknown): Promise<WebsiteErrorResponse> {
  const { safeWebsiteError } = await import("../../server/errors.server");
  return safeWebsiteError(cause);
}
