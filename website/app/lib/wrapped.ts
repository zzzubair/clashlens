import type { SummarizedSeasonRef } from "./contracts";
import { canonicalPlayerPath } from "./player-tag";

/** A Season Wrapped covers: ended, with its dates. */
export interface WrappedSeasonRef {
  seasonId: string;
  seasonStart: string;
  seasonEnd: string;
}

export type WrappedDayState = "played" | "unplayed" | "missing" | "outside";

export interface WrappedDay {
  day: number;
  state: WrappedDayState;
  netChange: number | null;
  eod: number | null;
  attackCount: number | null;
  defenseCount: number | null;
  attackGain: number | null;
  defenseLoss: number | null;
  resetRank: number | null;
}

export interface LeagueFigure {
  players: number;
  average: number;
  histogram: { from: number; to: number; count: number }[];
  yours: number | null;
  beatsPercent: number | null;
  bucket: number | null;
}

export interface WrappedSeason extends WrappedSeasonRef {
  coverageState: "complete" | "partial";
  daysObserved: number;
  startTrophies: number | null;
  finalTrophies: number | null;
  officialFinalRank: number;
  trackedFinalRank: number | null;
  correctionsOpen: boolean;
  totals: {
    attackCount: number | null;
    attackGain: number | null;
    defenseCount: number | null;
    defenseLoss: number | null;
    netTrophyChange: number | null;
  };
  /** Zero to three stars, each count null when unknown. */
  attackStars: (number | null)[];
  defenseStars: (number | null)[];
  days: WrappedDay[];
  rhythm: {
    bestDay: { day: number; netChange: number } | null;
    worstDay: { day: number; netChange: number } | null;
    longestPositiveStreak: number;
    perfectDays: number[];
    playedDays: number;
    unplayedDays: number;
    missingDays: number;
    outsideDays: number;
    fullAttackDays: number;
    bestDefenseDay: { day: number; defenses: number; trophiesLost: number } | null;
  };
}

export interface WrappedArmy {
  typeId: number;
  name: string;
  attacks: number;
  share: number;
  threeStarRate: number;
  leagueThreeStarRate: number | null;
  variant: { name: string; attacks: number } | null;
}

export interface Wrapped {
  tag: string;
  name: string | null;
  clan: string | null;
  /** Ended Seasons with the official final rank saved, newest first. */
  seasons: WrappedSeasonRef[];
  /** Ended Seasons still waiting for their official final rank. */
  waiting: WrappedSeasonRef[];
  story: WrappedStory | null;
}

export interface WrappedStory {
  season: WrappedSeason;
  league: {
    finalTrophies: LeagueFigure | null;
    offense: LeagueFigure | null;
    held: LeagueFigure | null;
    defense: LeagueFigure | null;
  };
  /** Null once the Season's battle detail is no longer kept. */
  detail: {
    attackCount: number;
    attackHoursUtc: number[];
    lateAttacks: number;
    lateHours: number;
    biggestTriple: {
      tag: string;
      name: string | null;
      day: number | null;
      resetRank: number;
      resetTrophies: number;
      trophyChange: number;
    } | null;
  } | null;
  armies: {
    offense: WrappedArmy[];
    offenseAttacks: number;
    toughestDefense: {
      name: string;
      defenses: number;
      trophiesLost: number;
      threeStars: number;
    } | null;
  } | null;
  persona: { key: string; name: string; reason: string };
}

export function wrappedPath(tag: string, seasonId?: string): string {
  const path = `${canonicalPlayerPath(tag)}/wrapped`;
  return seasonId ? `${path}?season=${encodeURIComponent(seasonId)}` : path;
}

/**
 * The newest Season of `seasons` that Wrapped covers at `nowMs`: tracked by
 * Clash Lens, ended, and with the game's official final rank saved. Null
 * when none is; Wrapped never stands in Clash Lens's own rank.
 */
export function wrappedEntry(
  seasons: SummarizedSeasonRef[],
  nowMs: number,
): SummarizedSeasonRef | null {
  let newest: SummarizedSeasonRef | null = null;
  for (const season of seasons) {
    if (
      season.source !== "tracked_summary" ||
      season.seasonEnd === null ||
      Date.parse(season.seasonEnd) > nowMs ||
      season.officialHistory?.finalPlacement == null
    )
      continue;
    if (newest === null || Date.parse(season.seasonEnd) > Date.parse(newest.seasonEnd!))
      newest = season;
  }
  return newest;
}

/** A share as a whole percent, rounded down so it never claims more. */
export function percent(share: number): string {
  return `${Math.floor(share * 100 + 1e-9)}%`;
}

export function signed(value: number): string {
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toLocaleString("en-US")}`;
}

/**
 * Attacks per hour of the day in a time zone `offsetMinutes` ahead of UTC
 * (as `-new Date().getTimezoneOffset()` gives), from per-UTC-hour counts.
 * Whole-hour zones move exactly; others take the hour their attacks start in.
 */
export function localHours(hoursUtc: number[], offsetMinutes: number): number[] {
  const shift = Math.floor(offsetMinutes / 60);
  return Array.from(
    { length: 24 },
    (_, hour) => hoursUtc[(((hour - shift) % 24) + 24) % 24] ?? 0,
  );
}

/** The busiest hour, the earliest of a tie, or null without attacks. */
export function busiestHour(hours: number[]): number | null {
  let best: number | null = null;
  hours.forEach((count, hour) => {
    if (count > 0 && (best === null || count > hours[best]!)) best = hour;
  });
  return best;
}

/** "9 PM", "12 AM". */
export function hourLabel(hour: number): string {
  const twelve = hour % 12 === 0 ? 12 : hour % 12;
  return `${twelve} ${hour < 12 ? "AM" : "PM"}`;
}

/** Share of attacks from midnight to 5 AM in the hours given. */
export function afterMidnightShare(hours: number[]): number {
  const total = hours.reduce((sum, count) => sum + count, 0);
  return total ? hours.slice(0, 5).reduce((sum, count) => sum + count, 0) / total : 0;
}

/** The comparison sentence under a league figure, or null without one. */
export function beatsLine(
  figure: LeagueFigure | null,
  kind: "trophies" | "offense" | "defense",
): string | null {
  if (figure?.beatsPercent == null) return null;
  const share = `${figure.beatsPercent}% of tracked Legends`;
  if (kind === "defense") return `Fewer trophies lost a defense than ${share}`;
  return kind === "offense" ? `Tripled more often than ${share}` : `Higher than ${share}`;
}

const counted = (value: number) => value.toLocaleString("en-US");

/** The poster's few numbers, the same on the page and in its image. */
export function posterStats(story: WrappedStory): { label: string; value: string }[] {
  const { season, league, armies } = story;
  const stats = [
    {
      label: "Final trophies",
      value: season.finalTrophies === null ? null : counted(season.finalTrophies),
    },
    { label: "Official final rank", value: `#${counted(season.officialFinalRank)}` },
    {
      label: "3-star rate",
      value: league.offense?.yours == null ? null : percent(league.offense.yours),
    },
    {
      label: "Lost a defense",
      value: league.defense?.yours == null ? null : league.defense.yours.toFixed(1),
    },
    {
      label: "Best day",
      value: season.rhythm.bestDay ? signed(season.rhythm.bestDay.netChange) : null,
    },
    {
      label: armies?.offense[0] ? "Top army" : "+320 days",
      value: armies?.offense[0]?.name ?? counted(season.rhythm.perfectDays.length),
    },
  ];
  return stats.filter(
    (stat): stat is { label: string; value: string } => stat.value !== null,
  );
}

/** "November": the month most of the Season's 28 Legend days fall in. */
export function seasonMonth(season: WrappedSeasonRef): string {
  const middle = Date.parse(season.seasonStart) + 14 * 86_400_000;
  return new Date(middle).toLocaleString("en-US", { month: "long", timeZone: "UTC" });
}

/** Places climbed from a Season low that make the arc a comeback. */
export const COMEBACK_PLACES = 500;

/**
 * The shape of the Season on the Clash Lens Daily board, from each day's
 * Reset rank: a comeback from the Season's low to the final Reset, else
 * the best place held, else the best Legend day. Board places only, never
 * the official final rank, so like is compared with like.
 */
export type StoryArc =
  | {
      kind: "comeback";
      lowRank: number;
      lowDay: number;
      finalRank: number;
      climbed: number;
    }
  | { kind: "peak"; rank: number; day: number }
  | { kind: "best-day"; day: number; netChange: number }
  | { kind: "days"; playedDays: number };

export function storyArc(season: WrappedSeason): StoryArc {
  let low: WrappedDay | null = null;
  let high: WrappedDay | null = null;
  for (const day of season.days) {
    if (day.resetRank === null) continue;
    if (low === null || day.resetRank > low.resetRank!) low = day;
    if (high === null || day.resetRank < high.resetRank!) high = day;
  }
  const finalRank = season.trackedFinalRank ?? season.days.at(-1)?.resetRank ?? null;
  if (
    low &&
    finalRank !== null &&
    low.day < 28 &&
    low.resetRank! - finalRank >= COMEBACK_PLACES
  )
    return {
      kind: "comeback",
      lowRank: low.resetRank!,
      lowDay: low.day,
      finalRank,
      climbed: low.resetRank! - finalRank,
    };
  if (high) return { kind: "peak", rank: high.resetRank!, day: high.day };
  const best = season.rhythm.bestDay;
  if (best && best.netChange > 0) return { kind: "best-day", ...best };
  return { kind: "days", playedDays: season.rhythm.playedDays };
}

export type SlideKey =
  | "opening"
  | "arc"
  | "finish"
  | "offense"
  | "defense"
  | "army"
  | "clock"
  | "scalp"
  | "persona";

/** The story's slides in order, each only when its numbers are known. */
export function storySlides(story: WrappedStory): SlideKey[] {
  const { season, league, detail, armies } = story;
  const keys: (SlideKey | false)[] = [
    "opening",
    "arc",
    "finish",
    (league.offense?.yours != null || season.attackStars[3] != null) && "offense",
    (league.defense?.yours != null || league.held?.yours != null) && "defense",
    !!armies?.offense[0] && "army",
    !!detail && detail.attackCount > 0 && "clock",
    !!detail?.biggestTriple && "scalp",
    "persona",
  ];
  return keys.filter((key): key is SlideKey => key !== false);
}
