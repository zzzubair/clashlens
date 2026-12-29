import type { SummarizedSeasonRef } from "./contracts";
import { canonicalPlayerPath } from "./player-tag";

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
  attackStars: (number | null)[];
  defenseStars: (number | null)[];
  days: WrappedDay[];
  rhythm: {
    partial: boolean;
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
  seasons: WrappedSeasonRef[];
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
  detail: {
    attackCount: number;
    attackTimes: number[];
    lateAttacks: number;
    lateHours: number;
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

export function percent(share: number): string {
  return `${Math.floor(share * 100 + 1e-9)}%`;
}

export function signed(value: number): string {
  return `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toLocaleString("en-US")}`;
}

export function localHours(times: number[], timeZone: string): number[] {
  const clock = new Intl.DateTimeFormat("en-US", {
    hour: "2-digit",
    hourCycle: "h23",
    timeZone,
  });
  const hours = Array.from({ length: 24 }, () => 0);
  for (const time of times) hours[Number(clock.format(time * 1000))]! += 1;
  return hours;
}

export function knownStars(stars: (number | null)[]): number {
  return stars.reduce<number>((sum, count) => sum + (count ?? 0), 0);
}

export function recorded(season: WrappedSeason): string {
  return season.rhythm.partial ? "recorded " : "";
}

export function busiestHour(hours: number[]): number | null {
  let best: number | null = null;
  hours.forEach((count, hour) => {
    if (count > 0 && (best === null || count > hours[best]!)) best = hour;
  });
  return best;
}

export function hourLabel(hour: number): string {
  const twelve = hour % 12 === 0 ? 12 : hour % 12;
  return `${twelve} ${hour < 12 ? "AM" : "PM"}`;
}

export function afterMidnightShare(hours: number[]): number {
  const total = hours.reduce((sum, count) => sum + count, 0);
  return total ? hours.slice(0, 5).reduce((sum, count) => sum + count, 0) / total : 0;
}

export function beatsLine(
  figure: LeagueFigure | null,
  kind: "trophies" | "offense" | "defense",
): string | null {
  if (figure?.beatsPercent == null) return null;
  const share = `${figure.beatsPercent}% of players`;
  if (kind === "defense") return `Fewer trophies lost a defense than ${share}`;
  return kind === "offense" ? `Tripled more often than ${share}` : `Higher than ${share}`;
}

export function seasonMonth(season: WrappedSeasonRef): string {
  const middle = Date.parse(season.seasonStart) + 14 * 86_400_000;
  return new Date(middle).toLocaleString("en-US", { month: "long", timeZone: "UTC" });
}

export const COMEBACK_PLACES = 500;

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
  "opening" | "arc" | "finish" | "offense" | "defense" | "army" | "clock" | "persona";

export function storySlides(story: WrappedStory): SlideKey[] {
  const { season, league, detail, armies } = story;
  const keys: (SlideKey | false)[] = [
    "opening",
    "arc",
    "finish",
    season.attackStars[3] != null && knownStars(season.attackStars) > 0 && "offense",
    (league.defense?.yours != null || league.held?.yours != null) && "defense",
    !!armies?.offense[0] && "army",
    !!detail && detail.attackCount > 0 && "clock",
    "persona",
  ];
  return keys.filter((key): key is SlideKey => key !== false);
}
