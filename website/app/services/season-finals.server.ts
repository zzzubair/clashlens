import type { LoginIdentity } from "../server/auth.server";
import type { MyFinish, SeasonFinals, SeasonFinalsRef } from "../lib/season-finals";
import {
  PythonApiError,
  isCanonicalPlayerTag,
  isInteger,
  isNullableString,
  isRecord,
  isString,
  isUtcTimestamp,
} from "./python-response.server";
import { requestJson } from "./python-transport.server";

const malformed = () => new PythonApiError(502, { error: "malformed" });

const isCount = (value: unknown, least: number): value is number =>
  isInteger(value) && value >= least;

/** The game's own final standings, the same for every visitor. */
export async function getSeasonFinals(
  season: string | null,
  page: number,
  pageSize: number,
): Promise<SeasonFinals> {
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (season !== null) query.set("season", season);
  const payload = await requestJson<unknown>(
    `/v1/leaderboards/finals?${query.toString()}`,
    { method: "GET" },
  );
  if (
    !isRecord(payload) ||
    !Array.isArray(payload.seasons) ||
    !Array.isArray(payload.entries) ||
    !isCount(payload.last_rank, 0) ||
    !isCount(payload.page_count, 1) ||
    payload.page !== page
  )
    throw malformed();
  return {
    seasons: payload.seasons.map(mapSeason),
    season: payload.season === null ? null : mapSeason(payload.season),
    lastRank: payload.last_rank,
    page,
    pageCount: payload.page_count,
    entries: payload.entries.map((entry) => {
      if (
        !isRecord(entry) ||
        !isCount(entry.rank, 1) ||
        !isCanonicalPlayerTag(entry.tag) ||
        !isNullableString(entry.name) ||
        !isCount(entry.trophies, 0) ||
        typeof entry.has_page !== "boolean"
      )
        throw malformed();
      return {
        rank: entry.rank,
        tag: entry.tag,
        name: entry.name,
        trophies: entry.trophies,
        hasPage: entry.has_page,
      };
    }),
  };
}

function mapSeason(value: unknown): SeasonFinalsRef {
  if (
    !isRecord(value) ||
    !isString(value.official_season_id) ||
    !isUtcTimestamp(value.season_start) ||
    !isUtcTimestamp(value.season_end) ||
    typeof value.published !== "boolean"
  )
    throw malformed();
  return {
    seasonId: value.official_season_id,
    seasonStart: value.season_start,
    seasonEnd: value.season_end,
    published: value.published,
  };
}

/**
 * The signed-in account's own linked players in one Season's list. The API
 * takes the account from the signed identity alone, so nothing in a request's
 * address can ask for another account's players.
 */
export async function getMyFinishes(
  identity: LoginIdentity,
  season: string,
): Promise<MyFinish[]> {
  const payload = await requestJson<unknown>(
    `/v1/account/season-finals/${encodeURIComponent(season)}`,
    { method: "GET", identity },
  );
  if (!isRecord(payload) || !Array.isArray(payload.players)) throw malformed();
  return payload.players.map((player) => {
    if (
      !isRecord(player) ||
      !isCanonicalPlayerTag(player.tag) ||
      !isNullableString(player.name)
    )
      throw malformed();
    const { tag, name, rank, trophies } = player;
    if (rank === null && trophies === null) return { tag, name, finish: null };
    if (!isCount(rank, 1) || !isCount(trophies, 0)) throw malformed();
    return { tag, name, finish: { rank, trophies } };
  });
}
