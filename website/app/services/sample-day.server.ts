import type { LinkedPlayerCard } from "../lib/account-contracts";
import type { RankedBattleEvent } from "../lib/contracts";
import type { ClockBattle, PlayerDay } from "../lib/dashboard";
import type { ClockData, SampleDay, SeasonData, SeasonDay } from "../lib/dashboard-cards";
import { getPlayerDay } from "./players.server";

const DAY_MS = 86_400_000;
const SLOTS = 8;

export function pickSampleDay(season: Pick<SeasonData, "days">): SeasonDay | null {
  let best: SeasonDay | null = null;
  let most = 0;
  for (const day of season.days) {
    if (day.kind !== "played") continue;
    const battles =
      Math.min(SLOTS, day.attacks ?? 0) + Math.min(SLOTS, day.defenses ?? 0);
    if (battles > 0 && battles >= most) [best, most] = [day, battles];
  }
  return best;
}

function battles(events: RankedBattleEvent[], kind: ClockBattle["kind"]): ClockBattle[] {
  return events
    .map((event) => ({
      at: Date.parse(event.battleTimestamp),
      kind,
      stars: event.stars,
      destruction: event.destructionPercentage,
      trophyChange: event.trophyChange,
      opponent: event.opponent.name,
    }))
    .filter((battle) => Number.isFinite(battle.at));
}

export interface SampleRead {
  sample: SampleDay;
  player: LinkedPlayerCard;
  day: PlayerDay;
  clock: ClockData;
}

export async function readSampleDay(
  season: SeasonData,
  player: LinkedPlayerCard,
): Promise<SampleRead | null> {
  const picked = pickSampleDay(season);
  if (picked === null || season.startMs === null) return null;
  const dayStartMs = season.startMs + (picked.day - 1) * DAY_MS;
  const dayEndMs = dayStartMs + DAY_MS;
  const saved = await getPlayerDay(
    player.tag,
    new Date(dayStartMs).toISOString().slice(0, 10),
  );
  const all = [
    ...battles(saved.offenseEvents, "attack"),
    ...battles(saved.defenseEvents, "defense"),
  ].filter((battle) => battle.at >= dayStartMs && battle.at < dayEndMs);
  if (all.length === 0) return null;
  const last = Math.max(...all.map((battle) => battle.at));
  const asOfMs = Math.min(dayEndMs - 60_000, last + 60_000);
  const before = season.days.find((day) => day.day === picked.day - 1);
  const sample = { day: picked.day, asOfMs };
  return {
    sample,
    player: { ...player, trophies: picked.endTrophies, rank: picked.rank },
    day: {
      dayStartMs,
      dayEndMs,
      dayNumber: picked.day,
      dayCount: season.dayCount,
      battles: all,
      complete: true,
      net: picked.net,
      gained: picked.offense,
      lost: picked.defense,
      attacks: picked.attacks,
      defenses: picked.defenses,
      lastResetRank: before?.rank ?? null,
      trophies: picked.endTrophies,
      observedAtMs: asOfMs,
      battlesObservedAtMs: asOfMs,
      openDefenses: null,
      autoDefenseEach: null,
    },
    clock: { dayStartMs, dayEndMs, battles: all, observedAtMs: asOfMs, sample },
  };
}
