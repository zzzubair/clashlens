import type { LoginIdentity } from "../server/auth.server";
import type {
  MyFinish,
  SeasonFinals,
  SeasonFinalsRef,
  SeasonFinalsSearch,
} from "../lib/season-finals";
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

export async function getSeasonFinals(
  season: string | null,
  page: number,
  pageSize: number,
  search: string,
  timeoutMs?: number,
): Promise<SeasonFinals> {
  const query = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (season !== null) query.set("season", season);
  if (search) query.set("q", search);
  const payload = await requestJson<unknown>(
    `/v1/leaderboards/finals?${query.toString()}`,
    { method: "GET", timeoutMs },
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
      if (!isRecord(entry) || typeof entry.has_page !== "boolean") throw malformed();
      return { ...mapFinisher(entry), hasPage: entry.has_page };
    }),
    search: payload.search === null ? null : mapSearch(payload.search),
  };
}

export async function getFinishedSeasons(): Promise<SeasonFinalsRef[]> {
  try {
    return (await getSeasonFinals(null, 1, 1, "", 1_000)).seasons;
  } catch {
    return [];
  }
}

function mapFinisher(value: unknown) {
  if (
    !isRecord(value) ||
    !isCount(value.rank, 1) ||
    !isCanonicalPlayerTag(value.tag) ||
    !isNullableString(value.name) ||
    !isCount(value.trophies, 0)
  )
    throw malformed();
  return {
    rank: value.rank,
    tag: value.tag,
    name: value.name,
    trophies: value.trophies,
  };
}

function mapSearch(value: unknown): SeasonFinalsSearch {
  if (
    !isRecord(value) ||
    typeof value.has_more !== "boolean" ||
    !Array.isArray(value.results)
  )
    throw malformed();
  return { hasMore: value.has_more, results: value.results.map(mapFinisher) };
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
