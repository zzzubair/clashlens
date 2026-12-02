import { formatCount, formatSigned, valueTone } from "../lib/number-format";
import { legendDayDate, rankMoves, validDay } from "../lib/legend-log-data";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import type {
  HistoricalSeasonDayEntry,
  HistoricalSeasonSummary,
  SavedDayBattles,
  WebsiteErrorResponse,
} from "../lib/contracts";
import { canonicalPlayerPath } from "../lib/player-tag";
import type { DayBattlesResponse } from "../routes/player-day";
import { legendDayKey, dayPresentation } from "../lib/player-lookup-text";
import { seasonDates, unavailableSeasonDates } from "../lib/season-end";
import { gapLabel, inGap, logGaps } from "../lib/season-shape";
import { DayMark, DayStatusNote, provisional } from "./DayStatus";
import { ErrorNotice } from "./ErrorNotice";
import { ShieldIcon, SwordIcon } from "./GameIcons";
import { BattleZone, DaySides, LogDate, LogHead, LogRank } from "./LegendLog";
import { SeasonStory } from "./SeasonStory";
import { SeasonSummary, type SummarySide } from "./SeasonSummary";

type PastShape = NonNullable<HistoricalSeasonSummary["seasonShape"]>;

/** A chosen past Season: its finish, then its saved days in the log's short rows. */
export function SelectedSeason({
  seasonId,
  bounds,
  listUnavailable,
  summary,
  dayBattles,
  error,
  menu,
}: {
  seasonId: string;
  bounds: { seasonStart: string | null; seasonEnd: string | null } | null;
  listUnavailable: boolean;
  summary: HistoricalSeasonSummary | null;
  /** The linked day's saved battles, when the page read them. */
  dayBattles: SavedDayBattles | null;
  error: WebsiteErrorResponse | null;
  menu: React.ReactNode;
}) {
  if (summary !== null) {
    const shape = summary.source === "tracked_summary" ? summary.seasonShape : null;
    return (
      <>
        <SeasonFinish summary={summary} shape={shape} menu={menu} />
        {shape ? <SeasonStory shape={shape} title="The Season in Legend I" /> : null}
        {shape ? (
          <SeasonDays summary={summary} shape={shape} dayBattles={dayBattles} />
        ) : null}
      </>
    );
  }
  const unavailableLabel = listUnavailable
    ? unavailableSeasonDates(seasonId)
    : seasonDates(bounds);
  return (
    <section className="data-section" aria-labelledby="historical-title">
      <div className="section-heading">
        <h2 id="historical-title">{unavailableLabel}</h2>
        {menu}
      </div>
      {error ? <ErrorNotice error={error} /> : null}
      <p className="section-note">Results for {unavailableLabel} are unavailable.</p>
    </section>
  );
}

function SeasonFinish({
  summary,
  shape,
  menu,
}: {
  summary: HistoricalSeasonSummary;
  shape: PastShape | null;
  menu: React.ReactNode;
}) {
  const tracked = summary.source === "tracked_summary";
  // A Season the player left or joined partway counts its Legend I days
  // only; one they left ends on the last Legend I total, with no final
  // placement (owner decisions, 28 October 2026).
  const partial = shape?.partial ? shape : null;
  const lastRun = partial?.runs.at(-1);
  const left = lastRun?.dropped ? lastRun : null;
  const { expected, saved } = partial?.legendDays ?? { expected: 0, saved: 0 };
  const side = (
    count: number | null,
    stars: Record<string, number | null>,
    unknown: number | null,
    played: "attacks" | "defenses",
  ): SummarySide => ({
    count,
    stars: [0, 1, 2, 3].map((star) => stars[star] ?? null),
    unknown,
    perDay: summary.summaryStatistics[played === "attacks" ? "attack" : "defense"].perDay,
    perBattle:
      summary.summaryStatistics[played === "attacks" ? "attack" : "defense"].perBattle,
  });
  return (
    <SeasonSummary
      title={seasonDates(summary)}
      controls={menu}
      {...(partial
        ? {
            meta: `${expected} Legend I ${expected === 1 ? "day" : "days"}${
              saved < expected ? ` · ${expected - saved} missing` : ""
            }`,
          }
        : tracked &&
          summary.coverageState !== "complete" && {
            // Every day can be saved and the Season still partial, when a day
            // or a total isn't confirmed.
            meta:
              summary.daysObserved < summary.dayCount
                ? `${summary.dayCount - summary.daysObserved} of ${summary.dayCount} days missing`
                : `All ${summary.dayCount} days saved, not all confirmed`,
          })}
      rank={
        left
          ? ["Final rank", `Left Legend I after Day ${left.last}`]
          : ["Final rank", finalRank(summary)]
      }
      finalRank={!left}
      trophies={
        left
          ? [
              "Last Legend I trophies",
              formatCount(partial?.lastLegendDay?.endTrophies ?? null),
            ]
          : [
              "Final trophies",
              formatCount(summary.officialHistory?.eodTrophies ?? summary.endTrophies),
            ]
      }
      {...(tracked && {
        attack: side(
          summary.attackCount,
          summary.attackStars,
          summary.attackStarsUnknown,
          "attacks",
        ),
        defense: side(
          summary.defenseCount,
          summary.defenseStars,
          summary.defenseStarsUnknown,
          "defenses",
        ),
      })}
    />
  );
}

// The official in-game placement, never Clash Lens's own leaderboard position.
function finalRank(summary: HistoricalSeasonSummary): string {
  const placement = summary.officialHistory?.finalPlacement ?? null;
  return placement === null ? "Not published yet" : `#${formatCount(placement)}`;
}

// Each saved day as one short row, like the Daily Legend log; opening it shows
// its evidence and the rest of its numbers. A day link opens its day.
function SeasonDays({
  summary,
  shape,
  dayBattles,
}: {
  summary: HistoricalSeasonSummary;
  shape: PastShape;
  dayBattles: SavedDayBattles | null;
}) {
  const selectedDay = validDay(useSearchParams()[0].get("day"));
  // Days outside Legend I, or before sign-up, as one row each stretch.
  const gaps = shape.partial ? logGaps(shape) : [];
  const rows = [
    ...summary.dailyEntries
      .filter((day) => !inGap(gaps, shape, day))
      .map((day) => ({ start: Date.parse(day.start), day })),
    ...gaps.map((gap) => ({ start: gap.lastStart, gap })),
  ].sort((a, b) => a.start - b.start);
  const moves = rankMoves(summary.dailyEntries);
  const { hash } = useLocation();
  // A day link opens at its row unless the link names a place on the page.
  useEffect(() => {
    if (!hash) document.getElementById(`legend-day-${selectedDay}`)?.scrollIntoView();
  }, [hash, selectedDay]);
  return (
    <section className="data-section" aria-label="Daily trophy totals">
      {selectedDay &&
      !summary.dailyEntries.some((day) => legendDayKey(day.start) === selectedDay) ? (
        <p className="section-note" role="status">
          No saved Legend log for {legendDayDate(selectedDay)}.
        </p>
      ) : null}
      <div className="log-card log-days">
        <LogHead />
        {rows.map((row) =>
          "gap" in row && row.gap ? (
            <p key={`gap-${row.start}`} className={`log-gap log-gap-${row.gap.kind}`}>
              {gapLabel(shape, row.gap)}
            </p>
          ) : "day" in row && row.day ? (
            <SeasonDay
              key={`${row.day.start}-${row.day.dayNumber ?? "unknown"}`}
              tag={summary.tag}
              seasonId={summary.seasonId}
              day={row.day}
              saved={
                dayBattles?.day === legendDayKey(row.day.start) ? dayBattles : undefined
              }
              selected={legendDayKey(row.day.start) === selectedDay}
              rankMove={
                row.day.dayNumber === null ? undefined : moves.get(row.day.dayNumber)
              }
            />
          ) : null,
        )}
      </div>
    </section>
  );
}

function SeasonDay({
  tag,
  seasonId,
  day,
  saved,
  selected,
  rankMove,
}: {
  tag: string;
  seasonId: string;
  day: HistoricalSeasonDayEntry;
  /** The day's battles, when the page came with them. */
  saved?: SavedDayBattles;
  selected: boolean;
  rankMove?: number;
}) {
  const { status, reasons, battleNet } = dayPresentation(day);
  const defense = day.defenseLoss === null ? null : -day.defenseLoss;
  const dayKey = legendDayKey(day.start);
  const [open, setOpen] = useState(selected);
  const battles = useDayBattles(tag, dayKey, open, saved);
  // A day opened before the page's scripts ran loads its battles once they do.
  const details = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (details.current?.open) setOpen(true);
  }, []);
  return (
    <details
      ref={details}
      className="log-day"
      onToggle={(event) => setOpen(event.currentTarget.open)}
      {...(selected && {
        id: `legend-day-${legendDayKey(day.start)}`,
        "aria-current": "date",
        open: true,
      })}
    >
      <summary className="log-row">
        <span className="log-when">
          <LogDate period={day.start} />
          <span className="log-day-meta">
            <small>
              {day.dayNumber === null ? "Day unknown" : `Day ${day.dayNumber}`}
            </small>
            <DayMark status={status} />
          </span>
        </span>
        <span className="log-trophies">
          <span className="log-stat">
            <small>Starting trophies</small>
            <strong>{formatCount(day.startTrophies)}</strong>
          </span>
          <span className="log-stat log-end">
            <small>End of day</small>
            <strong>{provisional(formatCount(day.endTrophies), day.eodState)}</strong>
          </span>
        </span>
        <span className="log-stat log-net">
          <small>Trophy change</small>
          <strong className={valueTone(day.netChange)}>
            {formatSigned(day.netChange)}
          </strong>
        </span>
        <LogRank rank={day.resetRank ?? null} move={rankMove} />
        <span className="log-battles">
          <span className="log-stat">
            <small>Attacks</small>
            <SwordIcon />
            <strong className={valueTone(day.attackGain)}>
              {formatSigned(day.attackGain)}
            </strong>
          </span>
          <span className="log-stat">
            <small>Defenses</small>
            <ShieldIcon />
            <strong className={valueTone(defense)}>{formatSigned(defense)}</strong>
          </span>
        </span>
      </summary>
      <div className="log-open">
        <DayStatusNote status={status} reasons={reasons} />
        <dl className="log-more">
          <div>
            <dt title="Recorded attacks minus recorded defenses, without the automatic defense loss at Reset.">
              Recorded battle net
            </dt>
            <dd>{formatSigned(battleNet)}</dd>
          </div>
          <div>
            <dt>EOD change from previous day</dt>
            <dd>{provisional(formatSigned(day.eodChange), day.eodChangeState)}</dd>
          </div>
          <div>
            <dt>Attacks recorded</dt>
            <dd>{formatCount(day.attacks)}</dd>
          </div>
          <div>
            <dt>Defenses recorded</dt>
            <dd>{formatCount(day.defenses)}</dd>
          </div>
          <div>
            <dt>Adjustment</dt>
            <dd>{formatAdjustment(day)}</dd>
          </div>
        </dl>
        <SavedBattles
          battles={battles}
          dayKey={dayKey}
          dayLink={`${canonicalPlayerPath(tag)}?season=${encodeURIComponent(seasonId)}&day=${dayKey}`}
          attack={[day.attackGain, day.attacks]}
          defense={[defense, day.defenses]}
          open={open}
          confirmed={status === "Verified"}
        />
      </div>
    </details>
  );
}

/**
 * A day's battles, read the first time it opens, never with the Season:
 * undefined until read, null when the read failed.
 */
function useDayBattles(
  tag: string,
  dayKey: string,
  open: boolean,
  saved: SavedDayBattles | undefined,
): SavedDayBattles | null | undefined {
  const [read, setRead] = useState<SavedDayBattles | null>();
  const asked = useRef(false);
  const battles = saved ?? read;
  useEffect(() => {
    if (!open || battles !== undefined || asked.current) return;
    asked.current = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15_000);
    // Not a router fetcher: its failed read would replace the whole page with an error.
    void fetch(`/resources/players/${encodeURIComponent(tag)}/days/${dayKey}`, {
      headers: { Accept: "application/json" },
      signal: controller.signal,
    })
      .then((response) => {
        if (!response.ok) throw new Error(String(response.status));
        return response.json() as Promise<DayBattlesResponse>;
      })
      .then(({ battles }) => battles ?? null)
      .catch(() => null)
      .then((battles) => {
        clearTimeout(timeout);
        setRead(battles);
      });
  }, [open, battles, tag, dayKey]);
  return battles;
}

const noChange = () => () => {};

/**
 * An opened ended day's attacks and defenses, as the current Season's log
 * shows them; a short line when none were saved or they can't be read.
 */
function SavedBattles({
  battles,
  dayKey,
  dayLink,
  attack,
  defense,
  open,
  confirmed,
}: {
  /** Undefined until read; null when the read failed. */
  battles: SavedDayBattles | null | undefined;
  dayKey: string;
  /** The day's own address, which reads its battles with the page. */
  dayLink: string;
  attack: [number | null, number | null];
  defense: [number | null, number | null];
  open: boolean;
  confirmed: boolean;
}) {
  const scripted = useSyncExternalStore(
    noChange,
    () => true,
    () => false,
  );
  if (battles === undefined)
    // Without scripts the day's own address brings its battles.
    return scripted ? (
      <p className="section-note" role="status">
        Loading attacks and defenses…
      </p>
    ) : (
      <p className="section-note">
        <Link to={dayLink}>Show attacks and defenses</Link>
      </p>
    );
  if (battles === null)
    return (
      <p className="section-note" role="status">
        Attacks and defenses for this day could not be loaded.{" "}
        <Link to={dayLink}>Try again</Link>
      </p>
    );
  if (battles.offenseEvents.length + battles.defenseEvents.length === 0)
    return (
      <p className="section-note">No attacks or defenses were saved for this day.</p>
    );
  return (
    <>
      <div className="log-open-head">
        <BattleZone day={battles} />
      </div>
      <DaySides
        day={battles}
        dayKey={dayKey}
        attack={attack}
        defense={defense}
        units={battles.armyUnits}
        open={open}
        confirmed={confirmed}
      />
    </>
  );
}

function formatAdjustment(day: HistoricalSeasonDayEntry): string {
  if (!day.hasAdjustment) return "No";
  if (day.adjustmentTotal === null) return "Yes · unknown amount";
  return `Yes · ${formatSigned(day.adjustmentTotal)}`;
}
