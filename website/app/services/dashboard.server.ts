import { parseCalendar } from "../lib/calendar";
import type { LinkedPlayerCard, ListedGroup } from "../lib/account-contracts";
import type {
  PlayerPage,
  RankedDaySummary,
  SummarizedSeasonRef,
  TrackedLeaderboard,
  TrackedPlayerEntry,
} from "../lib/contracts";
import type {
  CardId,
  DashboardSettings,
  LegendsHeld,
  OpponentRow,
  ClockBattle,
  PlayerDay,
  RankRange,
} from "../lib/dashboard";
import type {
  ArmyDays,
  ArmyHits,
  ArmyLens,
  ArmyOutcome,
  PlayerArmies,
} from "../lib/dashboard-armies";
import { ARMY_DEFAULT_DAYS, ARMY_MAX_DAYS, isArmyDays } from "../lib/dashboard-armies";
import {
  type CardDataMap,
  type CardReads,
  type ClockData,
  type CutoffsData,
  type GoalData,
  type GroupRow,
  type GroupWatchData,
  type PastBases,
  type RivalRow,
  type RivalsData,
  type SampleDay,
  type SeasonData,
  type SeasonDay,
} from "../lib/dashboard-cards";
import type { ComparedPlayer } from "../lib/group-comparison";
import { type LoginIdentity } from "../server/auth.server";
import { getGroupComparison } from "./group-comparison.server";
import { getTrackedLeaderboard } from "./leaderboard.server";
import { getPlayer, getPlayerSeasons } from "./players.server";
import {
  PythonApiError,
  isCanonicalPlayerTag,
  isInteger,
  isRecord,
  isString,
} from "./python-response.server";
import { requestJson } from "./python-transport.server";
import { type PythonClient } from "./python.server";

/** One player's dashboard numbers for today, from GET /v1/players/{tag}/today. */
export interface PlayerToday {
  calendar: import("../lib/contracts").Calendar;
  dayNumber: number | null;
  rankRange: RankRange | null;
  projectedRank: number | null;
  projectedRankPending: boolean;
  openDefenses: number | null;
  automaticDefenseEach: number | null;
  opponents: OpponentRow[] | null;
  boardComputedAtMs: number | null;
}

function malformed(): never {
  throw new PythonApiError(502, { error: "malformed" });
}

function count(value: unknown, max = Number.MAX_SAFE_INTEGER): number {
  if (!isInteger(value) || value < 0 || value > max) malformed();
  return value;
}

function nullable<T>(value: unknown, read: (value: unknown) => T): T | null {
  return value === null ? null : read(value);
}

function time(value: unknown): number {
  const parsed = isString(value) ? Date.parse(value) : Number.NaN;
  if (!Number.isFinite(parsed)) malformed();
  return parsed;
}

function opponent(value: unknown): OpponentRow {
  if (
    !isRecord(value) ||
    !isCanonicalPlayerTag(value.tag) ||
    !(value.name === null || isString(value.name)) ||
    !isRecord(value.hit) ||
    !Array.isArray(value.defenses)
  )
    malformed();
  const hit = value.hit;
  if (!isInteger(hit.trophy_change)) malformed();
  return {
    tag: value.tag,
    name: value.name,
    resetTrophies: nullable(value.reset_trophies, (item) => count(item)),
    hit: {
      stars: count(hit.stars, 3),
      destruction: count(hit.destruction_percentage, 100),
      trophyChange: hit.trophy_change,
      at: time(hit.battle_timestamp),
    },
    defenses: value.defenses.map((defense) => {
      if (
        !isRecord(defense) ||
        typeof defense.yours !== "boolean" ||
        !isInteger(defense.trophy_change) ||
        defense.trophy_change > 0
      )
        malformed();
      return {
        stars: count(defense.stars, 3),
        trophyChange: defense.trophy_change,
        yours: defense.yours,
      };
    }),
    observedAtMs: nullable(value.observed_at, time),
    legends: nullable(value.legends_held, legendsHeld),
  };
}

function legendsHeld(value: unknown): LegendsHeld {
  if (!isRecord(value)) malformed();
  const defenses = count(value.defenses);
  return {
    held: count(value.held, defenses),
    defenses,
    // A data service older than Trophies mode's comparison leaves it out.
    lost: nullable(value.lost ?? null, (item) => count(item)),
  };
}

function dayNumber(value: unknown): number {
  const day = count(value);
  if (day < 1) malformed();
  return day;
}

function opponents(value: unknown): OpponentRow[] {
  if (!Array.isArray(value)) malformed();
  return value.slice(0, 8).map(opponent);
}

export async function getPlayerToday(
  tag: string,
  waitForBoard = false,
): Promise<PlayerToday> {
  if (!isCanonicalPlayerTag(tag)) throw new PythonApiError(422, { error: "invalid_tag" });
  const payload = await requestJson<unknown>(
    `/v1/players/${encodeURIComponent(tag)}/today${waitForBoard ? "?wait_for_board=true" : ""}`,
    { method: "GET" },
  );
  if (!isRecord(payload) || payload.tag !== tag) malformed();
  const range = payload.rank_range;
  // A data service older than the projected place leaves both out.
  const pending = payload.projected_rank_pending ?? false;
  if (typeof pending !== "boolean") malformed();
  return {
    calendar: parseCalendar(payload.calendar) ?? malformed(),
    dayNumber: nullable(payload.season_day_number ?? null, dayNumber),
    rankRange: nullable(range, (item) => {
      if (!isRecord(item)) malformed();
      const best = count(item.best);
      const worst = count(item.worst);
      if (best < 1 || worst < best) malformed();
      return { best, worst };
    }),
    projectedRank: nullable(payload.projected_rank ?? null, (item) => {
      const rank = count(item);
      if (rank < 1) malformed();
      return rank;
    }),
    projectedRankPending: pending,
    openDefenses: nullable(payload.open_defenses, (item) => count(item, 8)),
    automaticDefenseEach: nullable(payload.automatic_defense_each, (item) => count(item)),
    opponents: nullable(payload.opponents, opponents),
    boardComputedAtMs: nullable(payload.board_computed_at, time),
  };
}

const BASES_TIMEOUT_MS = 15_000;

export async function getPlayerBases(tag: string, day: number): Promise<PastBases> {
  if (!isCanonicalPlayerTag(tag) || !Number.isInteger(day) || day < 1)
    throw new PythonApiError(422, { error: "invalid_request" });
  const payload = await requestJson<unknown>(
    `/v1/players/${encodeURIComponent(tag)}/bases?day=${day}`,
    { method: "GET", timeoutMs: BASES_TIMEOUT_MS },
  );
  if (!isRecord(payload) || payload.tag !== tag || payload.season_day_number !== day)
    malformed();
  return { dayNumber: day, rows: nullable(payload.opponents, opponents) };
}

export interface CardContext {
  client: PythonClient;
  selected: LinkedPlayerCard;
  settings: DashboardSettings;
  waitForBoard?: boolean;
  sample?: boolean;
  goalLine?: boolean;
  seasons?: Promise<SummarizedSeasonRef[] | null>;
}

const RIVALS_ABOVE = 3;
const RIVALS_BELOW = 3;
const RIVAL_ROWS = RIVALS_ABOVE + RIVALS_BELOW + 1;
const BOARD_PAGE = 10;

type PageReader = (tag: string) => Promise<PlayerPage | null>;

export function seasonData(page: PlayerPage): SeasonData {
  if (page.dashboardSeason === null)
    throw new PythonApiError(502, { error: "malformed" });
  return page.dashboardSeason;
}

function rivalSeason(page: PlayerPage) {
  if (page.rivalSeason === null) throw new PythonApiError(502, { error: "malformed" });
  return page.rivalSeason;
}

function legendDay(page: PlayerPage, today: PlayerToday | null): PlayerDay {
  const day = page.currentDay;
  const complete = day?.battlesComplete === true;
  const dayStartMs = Date.parse(page.calendar.day_start);
  const previous = [...page.recentDays, ...page.seasonDays].find(
    (finished) => Date.parse(finished.end ?? "") === dayStartMs,
  );
  const [profileAt, battlesAt] = [
    page.profile.freshness.observedAt,
    page.currentDayPublishedAt,
  ].map((value) => (value ? Date.parse(value) : Number.NaN));
  const observed = [profileAt, battlesAt].filter(Number.isFinite);
  return {
    dayStartMs: Date.parse(page.calendar.day_start),
    dayEndMs: Date.parse(page.calendar.day_end),
    dayNumber: page.season?.currentDayNumber ?? null,
    dayCount: page.season?.dayCount ?? null,
    battles: clockData(page).battles,
    complete,
    net: day?.trophyChange ?? day?.presentation?.battle_net_complete ?? null,
    gained: day?.offense.trophyGain ?? null,
    lost:
      day?.defense.trophyLoss === null || day?.defense.trophyLoss === undefined
        ? null
        : -day.defense.trophyLoss,
    attacks: day?.offense.attacks ?? null,
    defenses: day?.defense.defenses ?? null,
    lastResetRank: previous?.resetRank ?? null,
    trophies: page.profile.seasonResetPending ? null : page.profile.trophies,
    observedAtMs: observed.length ? Math.min(...observed) : null,
    battlesObservedAtMs: Number.isFinite(battlesAt) ? battlesAt : null,
    openDefenses: today?.openDefenses ?? null,
    autoDefenseEach: today?.automaticDefenseEach ?? null,
  };
}

function dayBattles(day: RankedDaySummary | null): ClockBattle[] {
  if (day === null) return [];
  return [
    ...day.offenseEvents.map((event) => ({ event, kind: "attack" as const })),
    ...day.defenseEvents.map((event) => ({ event, kind: "defense" as const })),
  ]
    .map(({ event, kind }) => ({
      at: Date.parse(event.battleTimestamp),
      kind,
      stars: event.stars,
      destruction: event.destructionPercentage,
      trophyChange: event.trophyChange,
      opponent: event.opponent.name,
    }))
    .filter((battle) => Number.isFinite(battle.at));
}

function clockData(page: PlayerPage): ClockData {
  const published = page.currentDayPublishedAt
    ? Date.parse(page.currentDayPublishedAt)
    : NaN;
  return {
    battles: dayBattles(page.currentDay),
    dayStartMs: Date.parse(page.calendar.day_start),
    dayEndMs: Date.parse(page.calendar.day_end),
    observedAtMs: Number.isFinite(published) ? published : null,
  };
}

const SLOTS = 8;
const DAY_MS = 86_400_000;

export interface SampleRead {
  sample: SampleDay;
  player: LinkedPlayerCard;
  day: PlayerDay;
  clock: ClockData;
}

export function sampleDay(
  page: Pick<PlayerPage, "recentDays" | "seasonDays" | "dashboardSeason">,
  player: LinkedPlayerCard,
): SampleRead | null {
  const season = page.dashboardSeason;
  if (season?.startMs == null) return null;
  const seasonStartMs = season.startMs;
  const finished = [...page.recentDays, ...page.seasonDays].sort(
    (a, b) => Date.parse(b.start) - Date.parse(a.start),
  );
  for (const summary of finished) {
    const saved = season.days.find((day) => day.day === summary.dayNumber);
    const dayStartMs = Date.parse(summary.start);
    const dayEndMs = Date.parse(summary.end ?? "");
    if (
      summary.state !== "Complete" ||
      summary.battlesComplete !== true ||
      saved?.kind !== "played" ||
      saved.endTrophies === null ||
      dayStartMs !== seasonStartMs + (saved.day - 1) * DAY_MS ||
      !Number.isFinite(dayEndMs)
    )
      continue;
    const battles = dayBattles(summary).filter(
      (battle) => battle.at >= dayStartMs && battle.at < dayEndMs,
    );
    const count = (kind: ClockBattle["kind"]) =>
      battles.filter((battle) => battle.kind === kind).length;
    if (count("attack") !== SLOTS || count("defense") !== SLOTS) continue;
    const last = Math.max(...battles.map((battle) => battle.at));
    const sample = { day: saved.day, asOfMs: Math.min(last + 60_000, dayEndMs - 1) };
    const before = season.days.find((day) => day.day === saved.day - 1);
    return {
      sample,
      player: { ...player, trophies: saved.endTrophies, rank: saved.rank },
      day: {
        dayStartMs,
        dayEndMs,
        dayNumber: saved.day,
        dayCount: season.dayCount,
        battles,
        complete: true,
        net: saved.net,
        gained: saved.offense,
        lost: saved.defense,
        attacks: saved.attacks,
        defenses: saved.defenses,
        lastResetRank: before?.rank ?? null,
        trophies: saved.endTrophies,
        observedAtMs: sample.asOfMs,
        battlesObservedAtMs: sample.asOfMs,
        openDefenses: null,
        autoDefenseEach: null,
      },
      clock: { dayStartMs, dayEndMs, battles, observedAtMs: sample.asOfMs, sample },
    };
  }
  return null;
}

async function lastReset(ctx: CardContext, pages: PageReader) {
  const page = await pages(ctx.selected.tag);
  if (page === null) return null;
  const season = seasonData(page);
  const finished = rivalSeason(page).finishedDays;
  return {
    page,
    season,
    finished,
    seasonId: page.season?.id ?? null,
    you: season.days.find((day) => day.day === finished) ?? null,
  };
}

function unlessMissing<T>(read: Promise<T>): Promise<T | null> {
  return read.catch((cause: unknown) => {
    if (cause instanceof PythonApiError && cause.status === 404) return null;
    throw cause;
  });
}

async function trophiesAt(
  rank: number,
  selector?: { officialSeasonId: string; dayNumber: number },
) {
  const board = await unlessMissing(
    getTrackedLeaderboard(1, selector ? "daily" : "live", rank - 1, selector),
  );
  const entry = board?.entries[0];
  return entry && entry.rank === rank
    ? { ...entry, calendar: board?.calendar ?? null }
    : null;
}

/**
 * Your trophies on one day's saved Reset board, taken before the automatic
 * defense loss like every line on it; null when it does not hold you at your
 * saved rank.
 */
async function boardTrophies(
  ctx: CardContext,
  seasonId: string | null,
  day: SeasonDay | null | undefined,
) {
  const rank = day?.rank ?? null;
  if (seasonId === null || !day || rank === null) return null;
  const entry = await trophiesAt(rank, {
    officialSeasonId: seasonId,
    dayNumber: day.day,
  });
  return entry?.tag === ctx.selected.tag ? entry.trophies : null;
}

function observedMs(times: (string | null | undefined)[]): number | null {
  const parsed = times.map((time) => Date.parse(time ?? ""));
  return parsed.length && parsed.every(Number.isFinite) ? Math.min(...parsed) : null;
}

function rivalPlaces(rank: number, total: number): number[] {
  const start = Math.max(
    1,
    Math.min(rank - RIVALS_ABOVE, total - RIVALS_ABOVE - RIVALS_BELOW),
  );
  const stop = Math.min(total, start + RIVALS_ABOVE + RIVALS_BELOW);
  return Array.from({ length: stop - start + 1 }, (_, index) => start + index);
}

function rowsAt(entries: TrackedPlayerEntry[], places: number[]): TrackedPlayerEntry[] {
  const tags = new Set<string>();
  return places.flatMap((place) => {
    const entry = entries.find((row) => row.rank === place);
    if (entry === undefined || tags.has(entry.tag)) return [];
    tags.add(entry.tag);
    return [entry];
  });
}

async function rivalEntries(
  first: TrackedLeaderboard,
  rank: number,
  read: (offset: number) => Promise<TrackedLeaderboard>,
): Promise<TrackedPlayerEntry[]> {
  const places = rivalPlaces(rank, first.totalEntries);
  const held = new Set(first.entries.map((entry) => entry.rank));
  const offsets = new Set(
    places
      .filter((place) => !held.has(place))
      .map((place) => Math.floor((place - 1) / BOARD_PAGE) * BOARD_PAGE),
  );
  const others = await Promise.all([...offsets].map(read));
  return rowsAt(
    [first, ...others].flatMap((board) => board.entries),
    places,
  );
}

function rivalsIn(board: TrackedLeaderboard, tag: string): TrackedPlayerEntry[] | null {
  const rank = board.entries.find((entry) => entry.tag === tag)?.rank;
  return rank === undefined
    ? null
    : rowsAt(board.entries, rivalPlaces(rank, board.totalEntries));
}

async function goalData(ctx: CardContext, pages: PageReader): Promise<GoalData | null> {
  const [page, line] = await Promise.all([
    pages(ctx.selected.tag),
    ctx.goalLine ? trophiesAt(ctx.settings.goal).catch(() => null) : null,
  ]);
  if (!page?.dashboardGoal) return null;
  const goal = { ...page.dashboardGoal, name: ctx.selected.name ?? ctx.selected.tag };
  if (!ctx.goalLine) return goal;
  const you = page.profile.seasonResetPending ? null : page.profile.trophies;
  return { ...goal, live: { line: line?.trophies ?? null, you } };
}

async function cutoffsData(
  ctx: CardContext,
  pages: PageReader,
): Promise<CutoffsData | null> {
  const lines = ctx.settings.cutoffs;
  const [reset, live] = await Promise.all([
    lastReset(ctx, pages),
    Promise.all(lines.map((top) => trophiesAt(top))),
  ]);
  const selector =
    reset && reset.finished !== null && reset.finished > 0 && reset.seasonId
      ? { officialSeasonId: reset.seasonId, dayNumber: reset.finished }
      : null;
  const [saved, youSaved] = selector
    ? await Promise.all([
        Promise.all(lines.map((top) => trophiesAt(top, selector))),
        boardTrophies(ctx, selector.officialSeasonId, reset?.you),
      ])
    : [null, null];
  const profile = reset?.page.profile ?? null;
  const you = profile === null || profile.seasonResetPending ? null : profile.trophies;
  return {
    calendar:
      reset?.page.calendar ?? live.find((entry) => entry?.calendar)?.calendar ?? null,
    name: ctx.selected.name ?? ctx.selected.tag,
    live: {
      lines: lines.map((top, index) => ({
        top,
        trophies: live[index]?.trophies ?? null,
      })),
      you,
      observedAtMs: observedMs([
        ...live.flatMap((entry) => (entry ? [entry.freshness.observedAt] : [])),
        ...(you === null ? [] : [profile?.freshness.observedAt]),
      ]),
    },
    reset: saved
      ? {
          lines: lines.map((top, index) => ({
            top,
            trophies: saved[index]?.trophies ?? null,
          })),
          you: youSaved,
        }
      : null,
  };
}

/** Today's totals, or the Season's averages a day, for one rival. */
function rivalNumbers(page: PlayerPage | null, mode: "live" | "season") {
  if (page === null) return { hitRate: null, offense: null, defense: null };
  if (mode === "live") {
    const day = page.currentDay;
    const attacks = day?.offense.attacks ?? null;
    const triples = day?.offense.threeStars ?? null;
    const loss = day?.defense.trophyLoss ?? null;
    return {
      hitRate: attacks && triples !== null ? triples / attacks : null,
      offense: day?.offense.trophyGain ?? null,
      defense: loss === null ? null : -loss,
    };
  }
  const { hitRate, offense, defense } = rivalSeason(page);
  return { hitRate, offense, defense };
}

async function rivalsData(
  ctx: CardContext,
  pages: PageReader,
  totals: PageReader,
): Promise<RivalsData | null> {
  const tag = ctx.selected.tag;
  // Only the Season rows need the last Reset; the live rows start without it.
  const resetRead = lastReset(ctx, pages);
  const lastRank = (page: PlayerPage | null) =>
    page === null ? null : rivalSeason(page).resetRank;
  const liveRows = async () => {
    // A read focused on one player holds their page of 7 and 5 places either
    // side, so all 7 rows everywhere but the board's last place. There, a read
    // focused on the fourth row it holds is used only if it alone holds all 7.
    const focused = (on: string) =>
      unlessMissing(getTrackedLeaderboard(RIVAL_ROWS, "live", 0, undefined, on));
    const whole = (board: TrackedLeaderboard | null) => {
      if (board === null) return null;
      const rows = rivalsIn(board, tag);
      return rows?.length === Math.min(board.totalEntries, RIVAL_ROWS) ? rows : null;
    };
    const first = await focused(tag);
    const near = first && rivalsIn(first, tag);
    if (!near) return null;
    const middle = near[RIVALS_ABOVE];
    const shown = whole(first) ?? (middle && whole(await focused(middle.tag))) ?? near;
    const read = await Promise.all(
      shown.map(async (entry) => [entry, await totals(entry.tag)] as const),
    );
    const rows = read.map(([entry, page]): RivalRow => {
      const before = lastRank(page);
      return {
        tag: entry.tag,
        name: entry.name,
        rank: entry.rank,
        trophies: entry.trophies,
        you: entry.tag === tag,
        moved: before === null ? null : before - entry.rank,
        ...rivalNumbers(page, "live"),
      };
    });
    // Trophies come from the board; today's numbers from each player's battles.
    const times = [
      ...shown.map((entry) => entry.freshness.observedAt),
      ...read.flatMap(([, page]) =>
        page?.currentDay ? [page.currentDayPublishedAt] : [],
      ),
    ];
    return { rows, observedAtMs: observedMs(times), calendar: first?.calendar ?? null };
  };
  const seasonRows = async () => {
    const reset = await resetRead;
    const rank = reset?.you?.rank ?? null;
    if (
      reset === null ||
      reset.finished === null ||
      rank === null ||
      reset.seasonId === null
    )
      return null;
    const selector = { officialSeasonId: reset.seasonId, dayNumber: reset.finished };
    const read = (offset: number) =>
      getTrackedLeaderboard(BOARD_PAGE, "daily", offset, selector);
    const first = await unlessMissing(
      read(Math.floor((rank - 1) / BOARD_PAGE) * BOARD_PAGE),
    );
    if (first === null) return null;
    const entries = await rivalEntries(first, rank, read);
    const rows = await Promise.all(
      entries.map(async (entry): Promise<RivalRow> => ({
        tag: entry.tag,
        name: entry.name,
        rank: entry.rank,
        trophies: entry.trophies,
        you: entry.tag === tag,
        moved: null,
        ...rivalNumbers(await totals(entry.tag), "season"),
      })),
    );
    return { rows, days: reset.finished };
  };
  const [live, season] = await Promise.all([liveRows(), seasonRows()]);
  return { live, season, calendar: live?.calendar ?? null };
}

function comparedRow(player: ComparedPlayer, name: string | null): GroupRow {
  const { attack, defense } = player;
  return {
    tag: player.tag,
    name: name ?? player.name ?? player.tag,
    you: player.you,
    trophies: player.trophies,
    gain: player.netPerDay,
    hitRate: attack.count ? attack.threeStars / attack.count : null,
    offense: attack.days ? attack.trophies / attack.days : null,
    defense: defense.days ? -defense.trophies / defense.days : null,
  };
}

async function groupWatchData(
  ctx: CardContext,
  pages: PageReader,
  identity: LoginIdentity,
): Promise<GroupWatchData | null> {
  const { groups, calendar } = await ctx.client.listGroups();
  const made = (item: ListedGroup) =>
    item.createdAt ? Date.parse(item.createdAt) : Number.POSITIVE_INFINITY;
  const ordered = [...groups].sort(
    (a, b) => made(a) - made(b) || a.name.localeCompare(b.name),
  );
  const group =
    ordered.find((item) => item.groupId === ctx.settings.group) ?? ordered[0] ?? null;
  const window = ctx.settings.groupWindow;
  const listed = ordered.map((item) => ({
    id: item.groupId,
    name: item.name,
    members: item.tags.length,
  }));
  if (group === null)
    return { calendar, groups: listed, groupId: null, window, days: null, rows: [] };
  const selected = ctx.selected.tag;
  if (window === "7") {
    const comparison = await getGroupComparison(identity, group.groupId, 7);
    // The group's members plus the selected account; never another linked account
    // unless it is a member, and never an account outside Legend I.
    const rows = comparison.players
      .filter(
        (player) =>
          (player.inGroup || player.tag === selected) &&
          player.status !== "not_in_legend",
      )
      .map((player) => comparedRow(player, null))
      .map((row) => ({ ...row, you: row.tag === selected }));
    return {
      calendar: comparison.calendar,
      groups: listed,
      groupId: group.groupId,
      window,
      days: 7,
      rows: byGain(rows),
    };
  }
  const tags = [...new Set([...group.tags, selected])];
  const read = await Promise.all(
    tags.map(async (tag) => [tag, await pages(tag)] as const),
  );
  let days: number | null = null;
  const rows = read.flatMap(([tag, page]): GroupRow[] => {
    if (page === null || page.trackingState === "not_in_legend") return [];
    const season = rivalSeason(page);
    if (season.finishedDays !== null)
      days = Math.max(days ?? season.finishedDays, season.finishedDays);
    return [
      {
        tag,
        name: page.profile.name || tag,
        you: tag === selected,
        trophies: page.profile.seasonResetPending ? null : page.profile.trophies,
        gain: season.netPerDay,
        hitRate: season.hitRate,
        offense: season.offense,
        defense: season.defense,
      },
    ];
  });
  return {
    calendar,
    groups: listed,
    groupId: group.groupId,
    window,
    days,
    rows: byGain(rows),
  };
}

function byGain(rows: GroupRow[]): GroupRow[] {
  return rows.sort(
    (a, b) =>
      (b.gain ?? Number.NEGATIVE_INFINITY) - (a.gain ?? Number.NEGATIVE_INFINITY) ||
      a.name.localeCompare(b.name),
  );
}

async function lastSeasonFinish(
  page: PlayerPage,
  seasonsRead: Promise<SummarizedSeasonRef[] | null>,
) {
  if (page.season === null) return null;
  const seasons = await seasonsRead;
  const history = seasons?.find(
    (season) =>
      season.seasonEnd !== null &&
      Date.parse(season.seasonEnd) === Date.parse(page.season!.anchor),
  )?.officialHistory;
  return history ? { rank: history.finalPlacement, trophies: history.eodTrophies } : null;
}

/**
 * Start the reads for each built card on the page, without waiting for
 * them: each card shows as soon as its own data arrives. Cards share one
 * read of each player page; a card whose reads fail gets null and says so,
 * without taking the other cards down.
 */
export function readCards(
  cards: readonly CardId[],
  ctx: CardContext,
  identity: LoginIdentity,
): CardReads {
  let calendar: PlayerPage["calendar"] | null = null;
  const read = new Map<string, Promise<PlayerPage | null>>();
  const pages: PageReader = (tag) => {
    if (!read.has(tag))
      read.set(
        tag,
        unlessMissing(
          tag === ctx.selected.tag && cards.includes("goal")
            ? getPlayer(tag, true, true, ctx.settings.goal)
            : getPlayer(tag, true, true),
        ).then((page) => {
          if (tag === ctx.selected.tag && page) calendar = page.calendar;
          return page;
        }),
      );
    return read.get(tag)!;
  };
  // Other players' cards show their days' totals, never their battles.
  const totalsRead = new Map<string, Promise<PlayerPage | null>>();
  const totals: PageReader = (tag) => {
    if (tag === ctx.selected.tag) return pages(tag);
    if (!totalsRead.has(tag))
      totalsRead.set(tag, unlessMissing(getPlayer(tag, false, true)));
    return totalsRead.get(tag)!;
  };
  const season = async () => {
    const page = await pages(ctx.selected.tag);
    return page === null ? null : seasonData(page);
  };
  // Legend day and Bases you attacked share one read of today's numbers.
  // Read before the shared board, or Legend day while its projected place is
  // worked out, each says so and the page asks again.
  let todayRead: Promise<PlayerToday | null> | undefined;
  const today = () =>
    (todayRead ??= getPlayerToday(ctx.selected.tag, ctx.waitForBoard)
      .then((read) => {
        calendar = read.calendar;
        return read;
      })
      .catch(() => null));
  const waiting = (read: PlayerToday | null, projecting = false) =>
    projecting || read?.boardComputedAtMs === null ? { boardPending: true as const } : {};
  const armies = async (lens: ArmyLens) => {
    const armies = await getPlayerArmies(ctx.selected.tag, lens, ARMY_DEFAULT_DAYS);
    return { tag: ctx.selected.tag, armies, calendar: armies.calendar };
  };
  const sample = async () => {
    const page = await pages(ctx.selected.tag);
    return page === null ? null : sampleDay(page, ctx.selected);
  };
  const readers: {
    [Card in keyof CardDataMap]: () => Promise<CardDataMap[Card] | null>;
  } = {
    "legend-day": async () => {
      if (ctx.sample) {
        const read = await sample();
        if (read === null) return null;
        const { player, day, sample: replayed } = read;
        return {
          player,
          day,
          sample: replayed,
          calendar: null,
          range: null,
          rangeAtMs: null,
          projected: null,
        };
      }
      // Without the page the card still shows the account's live trophies and rank.
      const [page, read] = await Promise.all([
        pages(ctx.selected.tag).catch(() => null),
        today(),
      ]);
      return {
        player: ctx.selected,
        calendar: page?.calendar ?? read?.calendar ?? null,
        day: page === null ? null : legendDay(page, read),
        range: read?.rankRange ?? null,
        rangeAtMs: read?.rankRange ? read.boardComputedAtMs : null,
        ...waiting(read, read?.projectedRankPending),
        projected: read?.projectedRank ?? null,
      };
    },
    bases: async () => {
      const read = await today();
      if (read === null) return null;
      return {
        dayNumber: read.dayNumber,
        rows: read.opponents,
        comparedAtMs: read.boardComputedAtMs,
        ...waiting(read),
      };
    },
    "armies-defense": () => armies("defense"),
    "armies-offense": () => armies("offense"),
    "legend-clock": async () => {
      if (ctx.sample) return (await sample())?.clock ?? null;
      const page = await pages(ctx.selected.tag);
      return page === null ? null : clockData(page);
    },
    goal: () => goalData(ctx, pages),
    "rivals-watch": () => rivalsData(ctx, pages, totals),
    "heat-map": season,
    cutoffs: () => cutoffsData(ctx, pages),
    "season-graph": async () => {
      // Read the Season list alongside the page instead of after it.
      const seasonsRead =
        ctx.seasons ?? getPlayerSeasons(ctx.selected.tag).catch(() => null);
      const page = await pages(ctx.selected.tag);
      if (page === null) return null;
      const lastSeason = await lastSeasonFinish(page, seasonsRead);
      return { ...seasonData(page), lastSeason };
    },
    "recent-form": season,
    "offense-consistency": season,
    "group-watch": () => groupWatchData(ctx, totals, identity),
  };
  return Object.fromEntries(
    cards
      .filter((card): card is keyof CardDataMap => Object.hasOwn(readers, card))
      .map((card) => [
        card,
        readers[card]()
          .then((value) =>
            value === null
              ? null
              : {
                  ...value,
                  calendar: ("calendar" in value ? value.calendar : null) ?? calendar,
                },
          )
          .catch(() => null),
      ]),
  ) as CardReads;
}

/**
 * Wait up to `ms` for the card reads. Those done by then go out with the
 * page; the rest stream in later. React holds a streamed card back for
 * 300 ms after it showed "Loading…", so a quick card is faster this way.
 */
export async function settleWithin(reads: CardReads, ms: number): Promise<CardReads> {
  const settled: Record<string, unknown> = {};
  const done = Object.entries(reads).map(async ([card, read]) => {
    settled[card] = await read;
  });
  let timer: ReturnType<typeof setTimeout> | undefined;
  await Promise.race([
    Promise.all(done),
    new Promise((resolve) => (timer = setTimeout(resolve, ms))),
  ]);
  clearTimeout(timer);
  return Object.fromEntries(
    Object.entries(reads).map(([card, read]) => [
      card,
      Object.hasOwn(settled, card) ? settled[card] : read,
    ]),
  ) as CardReads;
}

function hits(value: unknown): ArmyHits {
  if (!isRecord(value)) malformed();
  const battles = count(value.battles);
  return { battles, threeStars: count(value.three_stars, battles) };
}

function outcome(value: unknown): ArmyOutcome {
  if (!isRecord(value)) malformed();
  return { ...hits(value), trophies: count(value.trophies) };
}

/** One player's attacks or defenses per army type, from GET /v1/players/{tag}/armies. */
export async function getPlayerArmies(
  tag: string,
  lens: ArmyLens,
  days: ArmyDays,
): Promise<PlayerArmies> {
  if (!isCanonicalPlayerTag(tag) || !isArmyDays(days, lens))
    throw new PythonApiError(422, { error: "invalid_request" });
  const payload = await requestJson<unknown>(
    `/v1/players/${encodeURIComponent(tag)}/armies?lens=${lens}&days=${days}`,
    { method: "GET" },
  );
  if (
    !isRecord(payload) ||
    payload.tag !== tag ||
    payload.lens !== lens ||
    !(days === "season"
      ? payload.season === true &&
        isInteger(payload.days) &&
        payload.days >= 0 &&
        payload.days < ARMY_MAX_DAYS
      : payload.days === days) ||
    !Array.isArray(payload.covered_days) ||
    !Array.isArray(payload.rows) ||
    !isRecord(payload.total)
  )
    malformed();
  const span = payload.days as number;
  const calendar = parseCalendar(payload.calendar);
  if (calendar === null) malformed();
  return {
    calendar,
    lens,
    days: span,
    season: days === "season",
    coveredDays: payload.covered_days.slice(0, span).map(time),
    rows: payload.rows.slice(0, 64).map((row) => {
      if (!isRecord(row) || !isInteger(row.type_id) || !isString(row.name)) malformed();
      return {
        typeId: row.type_id,
        name: row.name,
        ...outcome(row),
        legends:
          lens === "offense"
            ? hits(row.legends)
            : row.legends === null
              ? null
              : outcome(row.legends),
      };
    }),
    total: outcome(payload.total),
    legendsTotal:
      lens === "defense" && payload.legends_total !== null
        ? outcome(payload.legends_total)
        : null,
  };
}
