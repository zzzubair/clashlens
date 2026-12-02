import { legendDayDate, rankMoves } from "../lib/legend-log-data";
import { formatCount, formatSigned, valueTone } from "../lib/number-format";
import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router";

import type { ArmyUnitNames } from "../lib/army";
import type { PlayerPage, RankedBattleEvent, RankedDaySummary } from "../lib/contracts";
import { copyArmyLink } from "../lib/game-links";
import { dayEnd, dayPresentation, legendDayKey } from "../lib/player-lookup-text";
import { canonicalPlayerPath } from "../lib/player-tag";
import { ArmyPortraits } from "./ArmyPortraits";
import { DayMark, DayStatusNote } from "./DayStatus";
import { FoldedBattles } from "./FoldedBattles";
import { ShieldIcon, Stars, SwordIcon } from "./GameIcons";
import { linkedBattleId } from "./LinkedBattle";

/** The change a day's bar shows: its saved change, or today's battles so far. */
function barChange(day: RankedDaySummary, isCurrentDay: boolean): number | null {
  return isCurrentDay && day.trophyChange === null && day.battlesComplete
    ? day.presentation!.battle_net_complete
    : day.trophyChange;
}

/** How far the log bars' shared track reaches each side of zero, in trophies. */
interface BarScale {
  up: number;
  down: number;
}

/** What a day's bar draws: its attacks' gain, its defenses' loss and its net. */
interface DayBar {
  gain: number;
  loss: number;
  net: number | null;
}

function dayBar(day: RankedDaySummary, isCurrentDay: boolean): DayBar {
  return {
    gain: day.offense.trophyGain ?? 0,
    loss: day.defense.trophyLoss ?? 0,
    net: barChange(day, isCurrentDay),
  };
}

/**
 * The track runs from the Season's biggest defense loss to its biggest attack
 * gain, so every day's two halves compare on one scale. It is at least 50
 * wide, so a quiet Season's small days stay small.
 */
function barScale(bars: DayBar[]): BarScale {
  const up = Math.max(0, ...bars.map(({ gain, net }) => Math.max(gain, net ?? 0)));
  const down = Math.max(0, ...bars.map(({ loss, net }) => Math.max(loss, -(net ?? 0))));
  return { up: Math.max(up, 50 - down), down };
}

/**
 * A day's split bar from the track's zero: attacks right in green, defenses
 * left in red, and a mark where the net lands, none when it is unknown.
 */
function swing({ gain, loss, net }: DayBar, { up, down }: BarScale) {
  const span = up + down;
  return {
    "--zero": down / span,
    "--gain": gain / span,
    "--loss": loss / span,
    "--net": (down + (net ?? 0)) / span,
    "--net-mark": net === null ? "none" : "block",
  } as React.CSSProperties;
}

// Out of the day's 8, so a missing battle reads as a gap in the records.
function recordedCount(value: number | null): string {
  return value === null
    ? "Count unknown"
    : `${formatCount(value)}${value <= 8 ? " of 8" : ""} recorded`;
}

/** The date in a log row: day and month shown, the year for screen readers. */
export function LogDate({ period }: { period: string }) {
  const label = legendDayDate(period);
  const year = label.lastIndexOf(" ");
  return year < 0 ? (
    <strong>{label}</strong>
  ) : (
    <strong>
      {label.slice(0, year)}
      <span className="sr-only">{label.slice(year)}</span>
    </strong>
  );
}

/** A day's Reset rank on a rank plate, gold to bronze in the top 3, over its move. */
export function LogRank({ rank, move }: { rank: number | null; move?: number }) {
  const places = formatCount(Math.abs(move ?? 0));
  return (
    <span
      className="log-stat log-rank"
      data-podium-rank={rank !== null && rank <= 3 ? rank : undefined}
    >
      <small>Reset rank</small>
      {rank === null ? (
        // A dash, so a missing rank beside a missing net never reads
        // "Unknown Unknown"; screen readers still hear the word.
        <strong className="stat-unavailable">
          <span aria-hidden="true">—</span>
          <span className="sr-only">Unknown</span>
        </strong>
      ) : (
        <strong className="rank-mark">{formatCount(rank)}</strong>
      )}
      {move ? (
        <span className={`log-rank-move ${valueTone(move)}`}>
          <span aria-hidden="true">
            <span className="rank-move-arrow">{move > 0 ? "▲" : "▼"}</span>
            {places}
          </span>
          <span className="sr-only">
            {`, ${move > 0 ? "up" : "down"} ${places} since the day before`}
          </span>
        </span>
      ) : null}
    </span>
  );
}

/**
 * The labels over a wide screen's log columns, for sighted readers; each row
 * names its own values. A phone's stacked rows read on their own.
 */
export function LogHead({
  scale,
}: {
  /** The bars' track, its zero line marked over their column. */
  scale?: BarScale;
}) {
  const zero = scale ? scale.down / (scale.up + scale.down) : 0;
  return (
    <div className="log-head" aria-hidden="true">
      <span>Date</span>
      <span>End of day</span>
      {scale ? (
        // The bars' zero line starts here, with the scale's two ends; the key
        // beside the title says what each side and the mark are. An end too
        // close to zero to fit its figure leaves it out.
        <span
          className="log-head-scale"
          style={{ "--zero": zero } as React.CSSProperties}
        >
          {zero > 0.15 ? <span data-at="low">−{scale.down}</span> : null}
          <span data-at="zero">0</span>
          {zero < 0.85 ? <span data-at="high">+{scale.up}</span> : null}
        </span>
      ) : (
        <span />
      )}
      {/* Where each day's trophies came from, then its net result, named
          with the bars' own mark. */}
      <span>Attacks</span>
      <span>Defenses</span>
      <span className="log-head-net">Net</span>
      <span>Reset rank</span>
    </div>
  );
}

/** What the bars' colours and mark are, in a few words beside the log's title. */
export function LogBarsKey() {
  return (
    <p className="log-bars-key">
      <span className="log-bars-lost">lost</span>
      <span className="log-bars-gained">gained</span>
      <span className="log-bars-net">net</span>
    </p>
  );
}

/** How many ended days a long log shows before its "Show all" fold. */
const LATEST = 7;

/**
 * The current Season's Legend days: today's day first on its own card, then
 * every other day, each one short row that opens to its battles.
 */
export function LegendLog({
  history,
  player,
  today,
  openDay,
  gaps = [],
}: {
  history: Array<{ day: RankedDaySummary; seasonDay: string }>;
  player: PlayerPage;
  now: number;
  today: RankedDaySummary | null;
  openDay: string | null;
  /** Rows standing for days with no Legend I battles, each placed by its last day. */
  gaps?: Array<{ start: number; label: string; kind: "outside" | "waiting" }>;
}) {
  const todayKey = today ? legendDayKey(today.start) : null;
  const moves = rankMoves(history.map(({ day }) => day));
  // Every day's bar shares one scale, so the Season's days compare at a glance.
  const scale = barScale(
    history.map(({ day }) => dayBar(day, legendDayKey(day.start) === todayKey)),
  );
  const day = ({ day, seasonDay }: (typeof history)[number]) => (
    <LegendDay
      key={legendDayKey(day.start)}
      day={day}
      player={player}
      seasonDay={seasonDay}
      isCurrentDay={legendDayKey(day.start) === todayKey}
      openDay={openDay}
      rankMove={day.dayNumber === null ? undefined : moves.get(day.dayNumber)}
      scale={scale}
    />
  );
  const current = history.filter(({ day }) => legendDayKey(day.start) === todayKey);
  const ended = history.filter(({ day }) => legendDayKey(day.start) !== todayKey);
  const rows = [
    ...ended.map((entry) => ({
      start: Date.parse(entry.day.start),
      entry,
    })),
    ...gaps.map((gap) => ({ start: gap.start, gap })),
  ].sort((a, b) => b.start - a.start);
  const row = (row: (typeof rows)[number]) =>
    "gap" in row && row.gap ? (
      <p key={`gap-${row.start}`} className={`log-gap log-gap-${row.gap.kind}`}>
        {row.gap.label}
      </p>
    ) : "entry" in row && row.entry ? (
      day(row.entry)
    ) : null;
  // A long log starts with its latest week; the rest sit one tap away, in a
  // fold that also opens without JavaScript. A linked day there opens it.
  let seen = 0;
  const fold =
    ended.length > LATEST + 3
      ? rows.findIndex((r) => "entry" in r && ++seen > LATEST)
      : -1;
  const older = fold < 0 ? [] : rows.slice(fold);
  const linked = older.some(
    (r) => "entry" in r && r.entry && legendDayKey(r.entry.day.start) === openDay,
  );
  return (
    <>
      {/* On a wide screen the columns are named over today's row too. */}
      {current.length > 0 ? (
        <>
          <LogHead scale={scale} />
          <div className="log-card log-today">{current.map(day)}</div>
        </>
      ) : null}
      <div className="log-card log-days">
        {ended.length > 0 && current.length === 0 ? <LogHead scale={scale} /> : null}
        {(fold < 0 ? rows : rows.slice(0, fold)).map(row)}
        {older.length > 0 ? (
          <details className="log-older" open={linked || undefined}>
            <summary className="show-all">
              <span className="log-older-show">Show all {ended.length} days</span>
              <span className="log-older-hide">Show the latest {LATEST} days</span>
            </summary>
            {older.map(row)}
          </details>
        ) : null}
      </div>
    </>
  );
}

function LegendDay({
  day,
  player,
  seasonDay,
  isCurrentDay,
  openDay,
  rankMove,
  scale,
}: {
  day: RankedDaySummary;
  player: PlayerPage;
  seasonDay: string;
  isCurrentDay: boolean;
  openDay: string | null;
  rankMove?: number;
  scale: BarScale;
}) {
  const dayKey = legendDayKey(day.start);
  const shown = dayPresentation(day);
  const end = dayEnd(day);
  const { status, reasons } = isCurrentDay ? shown : end;
  const { battleNet } = shown;
  const defense = day.defense.trophyLoss === null ? null : -day.defense.trophyLoss;
  const soFar = isCurrentDay && day.trophyChange === null && day.battlesComplete;
  const facts = [
    // An open day says where it started, on every screen.
    day.startTrophies != null ? (
      <span key="start" className="log-fact-start">
        Started at <b>{day.startTrophies.toLocaleString("en-GB")}</b>
      </span>
    ) : null,
    day.automaticDefenseLoss ? (
      <span key="automatic" title="Taken by the game at Reset for defenses not played">
        {formatSigned(-day.automaticDefenseLoss)} automatic loss
      </span>
    ) : null,
    !soFar && day.resetAdjustment ? (
      <span key="reset">
        {formatSigned(day.resetAdjustment.amount)} {day.resetAdjustment.kind} reset
      </span>
    ) : null,
  ].filter(Boolean);
  // Where the start came from sits with the day's status, behind its mark.
  const source = day.startTrophiesSource ? (
    <p>
      <strong>Start: {day.startTrophiesSource}.</strong>{" "}
      {day.startTrophiesSource === "Season rule"
        ? "Every Legend I player starts a Season on 5,000."
        : day.startTrophiesCalculation
          ? `${day.startTrophiesCalculation.trophies.toLocaleString("en-GB")} − (${formatSigned(day.startTrophiesCalculation.netChange)}) = ${day.startTrophies?.toLocaleString("en-GB")}.`
          : "The previous day's calculated end. No reading from the game has confirmed it yet."}
    </p>
  ) : null;
  return (
    <details
      className={isCurrentDay ? "log-day log-day-live" : "log-day"}
      id={`legend-day-${dayKey}`}
      open={openDay === dayKey}
    >
      <summary className="log-row" style={swing(dayBar(day, isCurrentDay), scale)}>
        <span className="log-when">
          <LogDate period={day.start} />
          <span className="log-day-meta">
            <small>{seasonDay}</small>
            {isCurrentDay ? <LiveBadge /> : <DayMark status={status} />}
          </span>
        </span>
        <span className="log-trophies">
          <span className="log-stat">
            <small>Starting trophies</small>
            <strong
              className={day.startTrophies == null ? "stat-unavailable" : undefined}
              title={
                day.startTrophiesCalculation
                  ? `${day.startTrophiesCalculation.trophies.toLocaleString("en-GB")} − (${formatSigned(day.startTrophiesCalculation.netChange)}) = ${day.startTrophies?.toLocaleString("en-GB")}`
                  : undefined
              }
            >
              {day.startTrophies == null
                ? "Unavailable"
                : day.startTrophies.toLocaleString("en-GB")}
            </strong>
          </span>
          <span className="log-stat log-end">
            <small>End of day</small>
            <strong
              className={
                isCurrentDay || end.trophies === null ? "stat-unavailable" : undefined
              }
            >
              {isCurrentDay
                ? "After Reset"
                : end.trophies === null
                  ? "Unavailable"
                  : end.trophies.toLocaleString("en-GB")}
            </strong>
          </span>
        </span>
        <span className="log-stat log-net">
          <small>Trophy change</small>
          {soFar ? (
            <>
              <strong className={valueTone(battleNet)}>{formatSigned(battleNet)}</strong>
              <span className="sr-only">so far</span>
            </>
          ) : (
            <strong className={valueTone(day.trophyChange)}>
              {formatSigned(day.trophyChange)}
            </strong>
          )}
        </span>
        {isCurrentDay ? (
          <span className="log-stat log-rank">
            <small>Reset rank</small>
            <strong className="stat-unavailable">After Reset</strong>
          </span>
        ) : (
          <LogRank rank={day.resetRank ?? null} move={rankMove} />
        )}
        <span className="log-battles">
          <span className="log-stat">
            <small>Attacks</small>
            <SwordIcon />
            <strong className={valueTone(day.offense.trophyGain)}>
              {formatSigned(day.offense.trophyGain)}
            </strong>
          </span>
          <span className="log-stat">
            <small>Defenses</small>
            <ShieldIcon />
            <strong className={valueTone(defense)}>{formatSigned(defense)}</strong>
          </span>
          {!soFar && day.trophyChange === null && battleNet !== null ? (
            <span>{formatSigned(battleNet)} from battles</span>
          ) : null}
        </span>
        {/* The day's bar: beside the numbers on a wide screen, under them on
            a phone. */}
        <span className="log-swing" aria-hidden="true" />
      </summary>
      <div className="log-open">
        {/* The day's start leads; its status stays one quiet mark beside it. */}
        <div className="log-open-head">
          {facts.length > 0 ? <p className="log-facts">{facts}</p> : null}
          <BattleZone day={day} />
          {isCurrentDay ? (
            reasons.length > 0 || source ? (
              // Today's why-not-final waits behind one line.
              <details className="day-status" data-status="Live">
                <summary>Final result confirmed after Reset</summary>
                <div className="day-status-tip">
                  {reasons.length > 0 ? <p>{reasons.join(" ")}</p> : null}
                  {source}
                </div>
              </details>
            ) : null
          ) : (
            // An ended day's status, quiet. "Verified" says what a reading
            // confirmed: the day's total, from the profile, which counts every
            // battle, even one whose own record is missing.
            <details className="day-status" data-status={status}>
              <summary>
                {status === "Verified" ? "Total confirmed from the profile" : status}
              </summary>
              <div className="day-status-tip">
                <DayStatusNote status={status} reasons={reasons} />
                {source}
              </div>
            </details>
          )}
        </div>
        <DaySides
          day={day}
          dayKey={dayKey}
          attack={[day.offense.trophyGain, day.offense.attacks]}
          defense={[defense, day.defense.defenses]}
          units={player.armyUnits ?? {}}
          open={openDay === dayKey}
          live={isCurrentDay}
          confirmed={!isCurrentDay && status === "Verified"}
        />
      </div>
    </details>
  );
}

/**
 * An open day's Attacks and Defenses: side by side on a wide screen, one at
 * a time behind a switch carrying their totals on a phone. The current
 * Season's log and an ended Season's opened day both show them.
 */
export function DaySides({
  day,
  dayKey,
  attack: [gained, attacks],
  defense: [lost, defenses],
  units,
  open,
  live = false,
  confirmed = false,
}: {
  day: Battles;
  dayKey: string;
  /** Each side's trophy total and how many battles it recorded. */
  attack: [number | null, number | null];
  defense: [number | null, number | null];
  units: ArmyUnitNames;
  open: boolean;
  live?: boolean;
  confirmed?: boolean;
}) {
  // Phones show one side of an open day at a time: Attacks, unless only
  // defenses are saved yet. A link to a defense opens on Defenses; the server
  // never sees the #battle- part, so it is read after hydration.
  const [side, setSide] = useState<"attack" | "defense">(() =>
    day.offenseEvents.length === 0 && day.defenseEvents.length > 0 ? "defense" : "attack",
  );
  const { hash } = useLocation();
  const defenseIds = day.defenseEvents.map((event) => event.battleId).join(" ");
  useEffect(() => {
    const linked = linkedBattleId(hash);
    if (linked && defenseIds.split(" ").includes(linked)) setSide("defense");
  }, [hash, defenseIds]);
  const dayLabel = legendDayDate(dayKey);
  return (
    <>
      <fieldset className="battle-switch">
        <legend className="sr-only">Show</legend>
        {(
          [
            ["attack", "Attacks", gained],
            ["defense", "Defenses", lost],
          ] as const
        ).map(([value, title, total]) => (
          <label key={value}>
            <input
              type="radio"
              name={`side-${dayKey}`}
              value={value}
              checked={side === value}
              onChange={() => setSide(value)}
            />
            {value === "attack" ? <SwordIcon /> : <ShieldIcon />}
            {title} <strong className={valueTone(total)}>{formatSigned(total)}</strong>
          </label>
        ))}
      </fieldset>
      <FoldedBattles open={open} day={day}>
        <BattleList
          title="Attacks"
          total={gained}
          count={attacks}
          events={day.offenseEvents}
          day={dayKey}
          dayLabel={dayLabel}
          units={units}
          live={live}
          confirmed={confirmed}
        />
        <BattleList
          title="Defenses"
          total={lost}
          count={defenses}
          events={day.defenseEvents}
          day={dayKey}
          dayLabel={dayLabel}
          units={units}
          live={live}
          confirmed={confirmed}
        />
      </FoldedBattles>
    </>
  );
}

/** A day's saved battles, each side in play order. */
type Battles = Pick<RankedDaySummary, "offenseEvents" | "defenseEvents">;

/** What today's slots need of a Legend day. */
export interface TodayBattles {
  presentation: RankedDaySummary["presentation"];
  dayNumber: number | null;
  battlesComplete?: boolean;
  offense: Pick<RankedDaySummary["offense"], "attacks" | "trophyGain">;
  defense: Pick<RankedDaySummary["defense"], "defenses" | "trophyLoss">;
  offenseEvents: TodayBattle[];
  defenseEvents: TodayBattle[];
}
type TodayBattle = Pick<
  RankedDaySummary["offenseEvents"][number],
  "battleTimestamp" | "stars" | "trophyChange"
>;

/**
 * Today's 8 attacks and 8 defenses as slots, as the dashboard's Legend day
 * card draws them: stars over the trophies each one moved, in the order
 * played, with dashed slots still to play, headed by the Legend day.
 */
/** Today's net so far, beside the player's trophies: the first thing a
 * Clasher asks of the day. A day with battles missing has no net to show. */
export function TodayNet({ day }: { day: TodayBattles }) {
  const net = day.presentation!.battle_net_complete;
  if (net === null) return null;
  return (
    <span className="today-net">
      <b className={valueTone(net)}>{formatSigned(net)}</b> today
    </span>
  );
}

export function TodaySlots({ day }: { day: TodayBattles }) {
  const defense = day.defense.trophyLoss === null ? null : -day.defense.trophyLoss;
  const sides = [
    ["attack", "Attacks", day.offense.attacks, day.offense.trophyGain, day.offenseEvents],
    ["defense", "Defenses", day.defense.defenses, defense, day.defenseEvents],
  ] as const;
  return (
    <div className="player-today" role="group" aria-label="Today's battles">
      {/* Names the day the slots belong to, apart from the Season chart under them. */}
      <p className="today-day">
        {day.dayNumber === null ? "Legend day" : `Legend day ${day.dayNumber}`}
      </p>
      {sides.map(([side, title, saved, total, events]) => {
        const played = [...events].sort(
          (a, b) => Date.parse(a.battleTimestamp) - Date.parse(b.battleTimestamp),
        );
        const count = saved ?? played.length;
        return (
          <div key={side} className={`today-side today-side-${side}`}>
            <p className="today-head" aria-hidden="true">
              {side === "attack" ? <SwordIcon /> : <ShieldIcon />}
              <span className="today-title">{title}</span> {count}/8
              {count > 0 ? (
                <b className={valueTone(total)}>{formatSigned(total)}</b>
              ) : null}
            </p>
            <ol className="today-slots" aria-label={`${count} of 8 ${side}s today`}>
              {Array.from({ length: 8 }, (_, index) => {
                const battle = played[index];
                return battle ? (
                  <li key={index} className="today-slot" data-stars={battle.stars}>
                    <span className="sr-only">
                      {battle.stars} stars, {formatSigned(battle.trophyChange)} trophies
                    </span>
                    <span className="today-stars" aria-hidden="true">
                      <Stars count={battle.stars} />
                    </span>
                    <span aria-hidden="true">{formatSigned(battle.trophyChange)}</span>
                  </li>
                ) : (
                  <li
                    key={index}
                    className="today-slot today-slot-empty"
                    aria-hidden="true"
                  />
                );
              })}
            </ol>
          </div>
        );
      })}
    </div>
  );
}

function LiveBadge() {
  return (
    <span className="log-live" aria-label="Today's Legend day, in progress">
      <span className="log-live-dot" aria-hidden="true" />
      In progress
    </span>
  );
}

// A linked day's Attacks and Defenses, from the days the page already has.
export function DayBattles({
  day,
  battles,
  units,
}: {
  day: string;
  battles: RankedDaySummary;
  units: ArmyUnitNames;
}) {
  return (
    <section className="data-section day-battles" aria-labelledby="day-battles-title">
      <h2 id="day-battles-title">Battles on {legendDayDate(day)}</h2>
      <BattleZone day={battles} />
      <div className="log-card battle-sides">
        {(["Attacks", "Defenses"] as const).map((title) => (
          <BattleList
            key={title}
            title={title}
            total={
              title === "Attacks"
                ? battles.offense.trophyGain
                : battles.defense.trophyLoss === null
                  ? null
                  : -battles.defense.trophyLoss
            }
            count={
              title === "Attacks" ? battles.offense.attacks : battles.defense.defenses
            }
            events={title === "Attacks" ? battles.offenseEvents : battles.defenseEvents}
            day={day}
            dayLabel={legendDayDate(day)}
            units={units}
          />
        ))}
      </div>
    </section>
  );
}

/**
 * One side of a day: its total, then one short row per battle. A day has 8
 * of each; the slots not recorded share one line. Each army, the opponent's
 * tag, their log and Copy army stay one tap away, so the result leads the row.
 */
function BattleList({
  title,
  total,
  count,
  events,
  day,
  dayLabel,
  units,
  live = false,
  confirmed = false,
}: {
  title: "Attacks" | "Defenses";
  total: number | null;
  count: number | null;
  events: RankedBattleEvent[];
  day: string;
  dayLabel: string;
  units: ArmyUnitNames;
  /** Today's empty slots are not recorded yet, not missing. */
  live?: boolean;
  /** The day's total came from the profile, so it counts the missing ones. */
  confirmed?: boolean;
}) {
  const [shown, setShown] = useState<ReadonlySet<string>>(new Set());
  const toggle = (battleId: string) =>
    setShown((current) => {
      const next = new Set(current);
      if (!next.delete(battleId)) next.add(battleId);
      return next;
    });
  // Show every saved battle; the game sometimes returns more than eight.
  const missing = 8 - events.length;
  const side = title === "Attacks" ? "attack" : "defense";
  return (
    <section className={`battle-side battle-side-${side}`} aria-label={title}>
      <div className="battle-side-head">
        {/* The log's words: attacks gained, defenses lost. */}
        <h3>
          {title} <span>{side === "attack" ? "gained" : "lost"}</span>{" "}
          <strong className={valueTone(total)}>{formatSigned(total)}</strong>{" "}
          <small>{recordedCount(count)}</small>
        </h3>
      </div>
      <ol className="battle-list">
        {events.map((event) => (
          <BattleRow
            key={event.battleId}
            event={event}
            side={side}
            day={day}
            dayLabel={dayLabel}
            units={units}
            open={shown.has(event.battleId)}
            onToggle={() => toggle(event.battleId)}
          />
        ))}
        {missing > 0 ? (
          <li className="battle-missing">
            {/* A confirmed day's unsaved battles still count in its total;
                only their details are gone. */}
            {live
              ? `${missing} ${missing === 1 ? side : `${side}s`} not recorded yet`
              : confirmed
                ? `${missing} ${missing === 1 ? side : `${side}s`} not listed, already in the total`
                : `${missing} ${side} record${missing === 1 ? "" : "s"} unavailable`}
          </li>
        ) : null}
      </ol>
    </section>
  );
}

function BattleRow({
  event,
  side,
  day,
  dayLabel,
  units,
  open,
  onToggle,
}: {
  event: RankedBattleEvent;
  side: "attack" | "defense";
  day: string;
  dayLabel: string;
  units: ArmyUnitNames;
  open: boolean;
  onToggle: () => void;
}) {
  const opponent = event.opponent.name ?? event.opponent.tag;
  const theirLog = `${canonicalPlayerPath(event.opponent.tag)}?day=${day}#battle-${encodeURIComponent(event.battleId)}`;
  const logName = `View ${opponent}'s Legend log for ${dayLabel}`;
  // A battle with an army: the whole line is one button that opens it, and
  // their log is one more tap, so a thumb on the name never leaves the page
  // by accident. Without one there is nothing to open, so the name is the
  // link to their log.
  if (!event.armyShareCode) {
    return (
      <li className={`battle-row battle-row-${side}`} id={`battle-${event.battleId}`}>
        <div className="battle-line">
          <span className="sr-only">
            {event.stars} stars, {event.destructionPercentage}% destruction,{" "}
            {formatSigned(event.trophyChange)} trophies
          </span>
          <span className="battle-score" aria-hidden="true">
            <Stars count={event.stars} />
            <small>{event.destructionPercentage}%</small>
          </span>
          <span className="battle-who">
            <Link
              className="battle-name"
              to={theirLog}
              aria-label={logName}
              title={event.opponent.tag}
            >
              <bdi>{opponent}</bdi>
            </Link>
            <small>
              <BattleTime value={event.battleTimestamp} />
              {event.perspectiveDisagreement ? (
                <span className="battle-disagreement">Result awaiting confirmation</span>
              ) : null}
            </small>
          </span>
          <strong
            className={`battle-change ${valueTone(event.trophyChange)}`}
            aria-hidden="true"
          >
            {formatSigned(event.trophyChange)}
          </strong>
        </div>
      </li>
    );
  }
  return (
    <li className={`battle-row battle-row-${side}`} id={`battle-${event.battleId}`}>
      <div className="battle-line">
        <span className="sr-only">
          {event.stars} stars, {event.destructionPercentage}% destruction,{" "}
          {formatSigned(event.trophyChange)} trophies
        </span>
        <span className="battle-score" aria-hidden="true">
          <Stars count={event.stars} />
          <small>{event.destructionPercentage}%</small>
        </span>
        <span className="battle-who">
          {/* A nameless opponent shows its tag once, as the name. */}
          <bdi className="battle-name">{opponent}</bdi>
          <small>
            <BattleTime value={event.battleTimestamp} />
            {event.perspectiveDisagreement ? (
              <span className="battle-disagreement">Result awaiting confirmation</span>
            ) : null}
          </small>
        </span>
        <strong
          className={`battle-change ${valueTone(event.trophyChange)}`}
          aria-hidden="true"
        >
          {formatSigned(event.trophyChange)}
        </strong>
        <button
          type="button"
          className="battle-toggle"
          aria-expanded={open}
          aria-controls={`more-${event.battleId}`}
          onClick={onToggle}
        >
          <span className="sr-only">{open ? "Hide army" : "Show army"}</span>
        </button>
      </div>
      {/* Their log link is always in the page, so it is there before scripts run. */}
      <div className="battle-more" id={`more-${event.battleId}`} hidden={!open}>
        <p>
          {event.opponent.name ? (
            <span className="player-tag">{event.opponent.tag}</span>
          ) : null}
          <Link className="battle-link" to={theirLog} aria-label={logName}>
            Their Legend log
          </Link>
          {open ? (
            <a
              className="battle-copy"
              href={copyArmyLink(event.armyShareCode)}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`Copy army from the battle against ${opponent}, opens in a new tab`}
            >
              Copy army
            </a>
          ) : null}
        </p>
        {open ? (
          <ArmyPortraits
            id={`army-${event.battleId}`}
            code={event.armyShareCode}
            names={units}
          />
        ) : null}
      </div>
    </li>
  );
}

let clock: Intl.DateTimeFormat | null = null;

/** A battle's time of day: UTC as the server wrote it, then the viewer's own,
 *  in the zone the open day names once. */
function BattleTime({ value }: { value: string }) {
  const [local, setLocal] = useState<string | null>(null);
  useEffect(() => {
    const date = new Date(value);
    clock ??= new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
    setLocal(Number.isNaN(date.getTime()) ? "Unknown" : clock.format(date));
  }, [value]);
  const utc = Number.isNaN(Date.parse(value))
    ? "Unknown"
    : new Date(value).toISOString().slice(11, 16);
  return (
    <time className="local-time" dateTime={value}>
      {local ?? utc}
    </time>
  );
}

/** An open day's time zone, named once so its battle rows show only the time. */
export function BattleZone({ day }: { day: Battles }) {
  const first = day.offenseEvents[0] ?? day.defenseEvents[0];
  return first ? (
    <small className="battle-zone" title="Times of these battles">
      <TimeZone at={first.battleTimestamp} />
    </small>
  ) : null;
}

/**
 * The zone a list's times are in, worded as the dashboard's clock says it
 * ("London time (GMT)"), with the short name on the day itself, so a day
 * before the clocks changed says BST: UTC until the page starts.
 */
function TimeZone({ at }: { at: string }) {
  const [zone, setZone] = useState("UTC time");
  useEffect(() => {
    const date = Number.isNaN(Date.parse(at)) ? new Date() : new Date(at);
    const { timeZone } = new Intl.DateTimeFormat().resolvedOptions();
    const place = timeZone.split("/").at(-1)?.replaceAll("_", " ");
    const short = new Intl.DateTimeFormat("en-GB", { timeZoneName: "short" })
      .formatToParts(date)
      .find((part) => part.type === "timeZoneName")?.value;
    if (place && timeZone !== "UTC")
      setZone(short ? `${place} time (${short})` : `${place} time`);
  }, [at]);
  return <>{zone}</>;
}
