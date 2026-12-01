import type {
  LeagueFigure,
  Wrapped,
  WrappedArmy,
  WrappedDay,
  WrappedSeasonRef,
  WrappedStory,
} from "../lib/wrapped";
import {
  PythonApiError,
  isCanonicalPlayerTag,
  isFiniteNumber,
  isInteger,
  isNullableString,
  isOneOf,
  isRecord,
  isString,
  isUtcTimestamp,
} from "./python-response.server";
import { requestJson } from "./python-transport.server";

/** A player's Season Wrapped for `seasonId`, or their newest one. */
export async function getWrapped(tag: string, seasonId: string | null): Promise<Wrapped> {
  const query = seasonId === null ? "" : `?season=${encodeURIComponent(seasonId)}`;
  const payload = await requestJson<unknown>(
    `/v1/players/${encodeURIComponent(tag)}/wrapped${query}`,
    { method: "GET" },
  );
  return mapWrapped(payload, tag);
}

function malformed(): never {
  throw new PythonApiError(502, { error: "malformed" });
}

function record(value: unknown): Record<string, unknown> {
  return isRecord(value) && !Array.isArray(value) ? value : malformed();
}

function list(value: unknown, max: number): unknown[] {
  return Array.isArray(value) && value.length <= max ? value : malformed();
}

function count(value: unknown): number {
  return isInteger(value) && value >= 0 ? value : malformed();
}

function whole(value: unknown): number {
  return isInteger(value) ? value : malformed();
}

function share(value: unknown): number {
  return isFiniteNumber(value) && value >= 0 && value <= 1 ? value : malformed();
}

function number(value: unknown): number {
  return isFiniteNumber(value) ? value : malformed();
}

function text(value: unknown): string {
  return isString(value) ? value : malformed();
}

function nullable<T>(value: unknown, read: (value: unknown) => T): T | null {
  return value === null ? null : read(value);
}

function rank(value: unknown): number {
  return isInteger(value) && value >= 1 ? value : malformed();
}

function seasonRef(value: unknown): WrappedSeasonRef {
  const season = record(value);
  if (
    !isString(season.official_season_id) ||
    !isUtcTimestamp(season.season_start) ||
    !isUtcTimestamp(season.season_end)
  )
    malformed();
  return {
    seasonId: season.official_season_id,
    seasonStart: season.season_start,
    seasonEnd: season.season_end,
  };
}

function figure(value: unknown): LeagueFigure {
  const item = record(value);
  const histogram = list(item.histogram, 64).map((value) => {
    const bucket = record(value);
    return {
      from: number(bucket.from),
      to: number(bucket.to),
      count: count(bucket.count),
    };
  });
  return {
    players: count(item.players),
    average: number(item.average),
    histogram,
    yours: nullable(item.yours, number),
    beatsPercent: nullable(item.beats_percent, (value) =>
      isInteger(value) && value >= 0 && value <= 100 ? value : malformed(),
    ),
    bucket: nullable(item.bucket, (value) =>
      isInteger(value) && value >= 0 && value < histogram.length ? value : malformed(),
    ),
  };
}

function stars(value: unknown): (number | null)[] {
  const item = record(value);
  return [0, 1, 2, 3].map((star) => nullable(item[String(star)], count));
}

function day(value: unknown, index: number): WrappedDay {
  const item = record(value);
  if (item.day !== index + 1) malformed();
  return {
    day: index + 1,
    state: isOneOf(item.state, ["played", "unplayed", "missing", "outside"] as const)
      ? item.state
      : malformed(),
    netChange: nullable(item.net_change, whole),
    eod: nullable(item.eod, count),
    attackCount: nullable(item.attack_count, count),
    defenseCount: nullable(item.defense_count, count),
    attackGain: nullable(item.attack_gain, count),
    defenseLoss: nullable(item.defense_loss, count),
    resetRank: nullable(item.reset_rank, rank),
  };
}

function story(payload: Record<string, unknown>): WrappedStory {
  const season = record(payload.season);
  const totals = record(season.totals);
  const rhythm = record(season.rhythm);
  const league = record(payload.league);
  const persona = record(payload.persona);
  const dayResult = (value: unknown) => {
    const item = record(value);
    return { day: count(item.day), netChange: whole(item.net_change) };
  };
  const detail = nullable(payload.detail, (value) => {
    const item = record(value);
    const hours = list(item.attack_hours_utc, 24).map(count);
    if (hours.length !== 24) malformed();
    return {
      attackCount: count(item.attack_count),
      attackHoursUtc: hours,
      lateAttacks: count(item.late_attacks),
      lateHours: count(item.late_hours),
      biggestTriple: nullable(item.biggest_triple, (value) => {
        const triple = record(value);
        return {
          tag: isCanonicalPlayerTag(triple.tag) ? triple.tag : malformed(),
          name: isNullableString(triple.name) ? triple.name : malformed(),
          day: nullable(triple.day, count),
          resetRank: rank(triple.reset_rank),
          resetTrophies: count(triple.reset_trophies),
          trophyChange: whole(triple.trophy_change),
        };
      }),
    };
  });
  const armies = nullable(payload.armies, (value) => {
    const item = record(value);
    return {
      offense: list(item.offense, 3).map((value): WrappedArmy => {
        const army = record(value);
        return {
          typeId: count(army.type_id),
          name: text(army.name),
          attacks: count(army.attacks),
          share: share(army.share),
          threeStarRate: share(army.three_star_rate),
          leagueThreeStarRate: nullable(army.league_three_star_rate, share),
          variant: nullable(army.variant, (value) => {
            const variant = record(value);
            return { name: text(variant.name), attacks: count(variant.attacks) };
          }),
        };
      }),
      offenseAttacks: count(item.offense_attacks),
      toughestDefense: nullable(item.toughest_defense, (value) => {
        const army = record(value);
        return {
          name: text(army.name),
          defenses: count(army.defenses),
          trophiesLost: count(army.trophies_lost),
          threeStars: count(army.three_stars),
        };
      }),
    };
  });
  return {
    season: {
      ...seasonRef(season),
      coverageState: isOneOf(season.coverage_state, ["complete", "partial"] as const)
        ? season.coverage_state
        : malformed(),
      daysObserved: count(season.days_observed),
      startTrophies: nullable(season.start_trophies, count),
      finalTrophies: nullable(season.final_trophies, count),
      officialFinalRank: rank(season.official_final_rank),
      trackedFinalRank: nullable(season.tracked_final_rank, rank),
      correctionsOpen: season.corrections_open === true,
      totals: {
        attackCount: nullable(totals.attack_count, count),
        attackGain: nullable(totals.attack_gain, count),
        defenseCount: nullable(totals.defense_count, count),
        defenseLoss: nullable(totals.defense_loss, count),
        netTrophyChange: nullable(totals.net_trophy_change, whole),
      },
      attackStars: stars(season.attack_stars),
      defenseStars: stars(season.defense_stars),
      days: (() => {
        const days = list(season.days, 28).map(day);
        return days.length === 28 ? days : malformed();
      })(),
      rhythm: {
        bestDay: nullable(rhythm.best_day, dayResult),
        worstDay: nullable(rhythm.worst_day, dayResult),
        longestPositiveStreak: count(rhythm.longest_positive_streak),
        perfectDays: list(rhythm.perfect_days, 28).map(count),
        playedDays: count(rhythm.played_days),
        unplayedDays: count(rhythm.unplayed_days),
        missingDays: count(rhythm.missing_days),
        outsideDays: count(rhythm.outside_days),
        fullAttackDays: count(rhythm.full_attack_days),
        bestDefenseDay: nullable(rhythm.best_defense_day, (value) => {
          const item = record(value);
          return {
            day: count(item.day),
            defenses: count(item.defenses),
            trophiesLost: count(item.trophies_lost),
          };
        }),
      },
    },
    league: {
      finalTrophies: nullable(league.final_trophies, figure),
      offense: nullable(league.offense, figure),
      held: nullable(league.held, figure),
      defense: nullable(league.defense, figure),
    },
    detail,
    armies,
    persona: {
      key: text(persona.key),
      name: text(persona.name),
      reason: text(persona.reason),
    },
  };
}

export function mapWrapped(value: unknown, tag: string): Wrapped {
  const payload = record(value);
  if (
    payload.kind !== "season-wrapped" ||
    payload.tag !== tag ||
    !isNullableString(payload.name) ||
    !isNullableString(payload.clan)
  )
    malformed();
  return {
    tag,
    name: payload.name,
    clan: payload.clan,
    seasons: list(payload.seasons, 200).map(seasonRef),
    waiting: list(payload.waiting, 200).map(seasonRef),
    story: payload.season === null ? null : story(payload),
  };
}
