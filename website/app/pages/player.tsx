import { Suspense, useMemo, useState } from "react";
import {
  Await,
  Form,
  Link,
  useLoaderData,
  useLocation,
  useNavigate,
  useSearchParams,
  type ShouldRevalidateFunctionArgs,
} from "react-router";
import type {
  HistoricalSeasonSummary,
  PastSeasonFinish,
  PlayerLookup,
  PlayerPage,
  RankedBattleEvent,
  RankedDaySummary,
  SummarizedSeasonRef,
} from "../lib/contracts";
import type { PlayerLoaderData } from "./data/player.server";
import type { LiveRankRead } from "../components/PlayerHeading";
import { pageMeta } from "../lib/blog";
import { copyArmyLink, clanProfileLink, playerProfileLink } from "../lib/game-links";
import {
  lookupExplanation,
  lookupMessage,
  newestPlayer,
  playerLookupView,
  explainsNoResults,
  trackedSeasons,
} from "../lib/player-lookup-text";
import { addToGroupPath, canonicalPlayerPath } from "../lib/player-tag";
import { RefreshProgress, refreshInProgress } from "../components/RefreshProgress";
import { LinkedBattle } from "../components/LinkedBattle";
import { ArmyDrawing } from "../ui/army-art";
import { formatTimestamp } from "../components/Provenance";
import { seasonDates } from "../lib/season-end";
import { gapLabel, inGap, logGaps } from "../lib/season-shape";
import { rankMoves } from "../lib/legend-log-data";
import { Sky } from "../ui/sky";
import { TrophyStep } from "../ui/pixel";
import {
  BattleClock,
  PathChart,
  Slots,
  StarTiles,
  type PathPoint,
  type Slot,
} from "../ui/charts";
import { MedalKey } from "../ui/army-charts";
import { Icon } from "../ui/icons";
import {
  Delta,
  Notice,
  Stars,
  ago,
  Clock,
  dayDate,
  nameFit,
  num,
  playerPath,
  signed,
} from "../ui/parts";
import { usePlayerModel, legendDayKey } from "./player-model";
import "./player.css";

export { loader } from "./data/player.server";

export function meta({ loaderData }: { loaderData?: PlayerLoaderData }) {
  const tag = loaderData?.requestedTag;
  if (!tag || !loaderData.origin) return [{ title: "Player not found · Clash Lens" }];
  const player = newestPlayer(loaderData.refreshStatus, loaderData);
  const { trackedPlayer, lookup } = playerLookupView(
    player?.tag === tag ? player : null,
    loaderData.lookup,
    explainsNoResults(loaderData.lookup),
  );
  const name = (trackedPlayer ?? lookup)?.profile?.name.trim();
  return pageMeta({
    title: name ? `${name} (${tag})` : `Player ${tag}`,
    description: "Legend League days, battles and Season history on Clash Lens.",
    url: `${loaderData.origin}${canonicalPlayerPath(tag)}`,
    origin: loaderData.origin,
    type: "website",
    image: "/images/og-clashlens.png",
    imageAlt: "The Clash Lens logo",
  });
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

export function shouldRevalidate({
  currentUrl,
  nextUrl,
  defaultShouldRevalidate,
}: ShouldRevalidateFunctionArgs) {
  return currentUrl.search !== nextUrl.search || defaultShouldRevalidate;
}

/** A day's trophies at its closing Reset, before the automatic defense loss. */
function resetTotal(day: RankedDaySummary): number | null {
  return day.displayEnd?.before_reset ?? day.displayEnd?.after_reset ?? null;
}

function slotsOf(events: RankedBattleEvent[]): Slot[] {
  return [...events]
    .sort((a, b) => Date.parse(a.battleTimestamp) - Date.parse(b.battleTimestamp))
    .map((e) => ({
      trophies: e.trophyChange,
      stars: e.stars,
      label: `${e.opponent.name ?? e.opponent.tag}: ${e.stars}★ ${e.destructionPercentage}% ${signed(e.trophyChange)}`,
    }));
}

/** Up to 28 recent Legend days, oldest first, across a Season start. */
function recentPath(
  player: PlayerPage,
  liveTrophies: number | null,
  today: RankedDaySummary | null,
): PathPoint[] {
  const byStart = new Map<string, RankedDaySummary>();
  for (const day of [
    ...player.recentDays,
    ...player.seasonDays,
    ...(player.currentDay ? [player.currentDay] : []),
  ])
    byStart.set(day.start, day);
  const days = [...byStart.values()]
    .sort((a, b) => Date.parse(a.start) - Date.parse(b.start))
    .slice(-28);
  return days.map((day, i) => {
    const live = today !== null && day.start === today.start;
    const prev = days[i - 1];
    return {
      key: day.start,
      label: dayDate(day.start),
      end: live ? liveTrophies : resetTotal(day),
      gain: day.offense.trophyGain ?? sum(day.offenseEvents),
      loss: -(day.defense.trophyLoss ?? -sum(day.defenseEvents)),
      net:
        day.trophyChange ??
        (day.displayEnd && day.startTrophies != null && resetTotal(day) != null
          ? resetTotal(day)! - day.startTrophies
          : null),
      rank: day.resetRank ?? null,
      live,
      seasonStart:
        !!prev &&
        (day.dayNumber === 1 ||
          (prev.seasonId !== null &&
            day.seasonId !== null &&
            prev.seasonId !== day.seasonId)),
      note: live ? "so far today" : undefined,
    };
  });
}

function sum(events: RankedBattleEvent[]) {
  return events.reduce((t, e) => t + e.trophyChange, 0);
}

export default function PlayerRoute() {
  const data = useLoaderData() as unknown as PlayerLoaderData;
  // A new player or Season starts with no Refresh in progress or its result.
  return (
    <PlayerView
      key={`${data.requestedTag ?? "none"} ${data.selectedSeason ?? "now"}`}
      data={data}
    />
  );
}

function PlayerView({ data }: { data: PlayerLoaderData }) {
  const m = usePlayerModel(data);
  const location = useLocation();
  const back = (location.state as { back?: { to: string; label: string } } | null)?.back;

  if (m.trackedPlayer === null)
    return (
      <LookupView data={data} lookup={m.lookup} timedOut={m.lookupWait === "exhausted"} />
    );

  const p = m.trackedPlayer;
  const pending = m.seasonExpired || !!p.profile.seasonResetPending;
  const refreshPath = `/resources/players/${encodeURIComponent(p.tag)}/refresh`;
  const refreshError = m.refreshFailure ?? data.refreshError;
  const refreshing =
    refreshInProgress(m.visibleStatus, refreshError !== null) ||
    m.refreshFetcher.state !== "idle";
  const today = pending ? null : m.today;
  const points = pending ? [] : recentPath(p, p.profile.trophies, today);

  return (
    <main id="main-content" tabIndex={-1} className="pl">
      <Sky hero>
        <header className="wrap pl-hero">
          {back ? (
            <Link className="crumbs" to={back.to}>
              {back.label}
            </Link>
          ) : null}
          <div className="pl-id">
            <h1 className={`t-display pl-name ${nameFit(p.profile.name || p.tag)}`}>
              {p.profile.name || p.tag}
            </h1>
            <p className="pl-sub">
              <span>{p.tag}</span>
              <Clan
                data={data}
                fallback={p.profile.clan}
                fallbackTag={p.profile.clanTag ?? null}
              />
              {data.crews?.map((c) => (
                <Link key={c.crewId} to={`/crews/${c.crewId}`}>
                  {c.name}
                </Link>
              ))}
            </p>
          </div>
          <div className="pl-score">
            {pending ? (
              <div>
                <p className="t-title">Waiting for this player’s Season reset</p>
                <p className="t-small">Last saved: {num(p.profile.trophies)}</p>
              </div>
            ) : (
              <TrophyStep
                place={<LiveRank rank={data.liveRank} tag={p.tag} />}
                value={<span className="pl-trophies">{num(p.profile.trophies)}</span>}
              >
                <span>trophies</span>
                {today ? (
                  <span>
                    <Delta
                      value={
                        today.trophyChange ??
                        sum(today.offenseEvents) + sum(today.defenseEvents)
                      }
                    />{" "}
                    today
                  </span>
                ) : null}
              </TrophyStep>
            )}
          </div>
          <div className="pl-tools">
            <time
              className="t-small player-updated"
              dateTime={p.profile.freshness.observedAt}
              title={formatTimestamp(p.profile.freshness.observedAt)}
            >
              updated {ago(p.profile.freshness.observedAt, m.now) ?? "recently"}
            </time>
            <m.refreshFetcher.Form
              method="post"
              action={refreshPath}
              className="player-refresh-form"
            >
              <input
                type="hidden"
                name="idempotencyKey"
                value={data.noJsIdempotencyKey}
                readOnly
              />
              <button
                type="submit"
                className={`icon-btn${refreshing ? " spin" : ""}`}
                aria-label={refreshing ? "Refreshing" : "Refresh from the game"}
                data-tip={refreshing ? "Refreshing…" : "Refresh"}
                disabled={refreshing}
                name="refresh"
                value="public"
                onClick={(e) => {
                  e.preventDefault();
                  m.startRefresh(
                    { idempotencyKey: data.noJsIdempotencyKey },
                    refreshPath,
                  );
                }}
              >
                <Icon name="refresh" />
              </button>
            </m.refreshFetcher.Form>
            <Link
              className="icon-btn"
              to={addToGroupPath(p.tag)}
              aria-label="Add to a watchlist"
              data-tip="Add to watchlist"
            >
              <Icon name="bookmark" />
            </Link>
            <a
              className="icon-btn"
              href={playerProfileLink(p.tag)}
              aria-label="Open in Clash of Clans"
              data-tip="Open in game"
              data-tip-side="left"
            >
              <Icon name="external" />
            </a>
          </div>
        </header>
      </Sky>

      <div className="wrap pl-body">
        {refreshError ? <Notice tone="bad">{refreshError.error.message}</Notice> : null}
        {m.visibleStatus ? (
          <RefreshProgress status={m.visibleStatus} failed={refreshError !== null} />
        ) : null}
        <LinkedBattle
          log={data.selectedSeason === null ? m.history.map(({ day }) => day) : []}
          day={m.pastDay}
        />
        {m.pastDayKey ? (
          <PastDay day={m.pastDayKey} battles={m.pastDay} units={p.armyUnits} />
        ) : null}
        {data.lookupError ? (
          <Notice tone="bad">{data.lookupError.error.message}</Notice>
        ) : null}
        {p.profile.notFoundAt ? (
          <Notice>Clash of Clans did not find this tag at its latest check.</Notice>
        ) : null}

        {today ? <TodayBand day={today} /> : null}

        {/* The Season and its menu come first, this Season or an ended one. */}
        <SeasonBand data={data} player={p} />

        {data.selectedSeason === null && points.length > 1 ? (
          <section className="band pl-path" aria-labelledby="pl-path-h">
            <div className="band-head">
              <h2 id="pl-path-h" className="t-title">
                Last {points.length} days
              </h2>
              <p className="t-small">Trophies at each Reset</p>
            </div>
            <PathChart points={points} />
          </section>
        ) : null}

        <div className={data.selectedSeason === null ? "pl-lower" : "pl-lower past"}>
          {data.selectedSeason === null ? (
            <div className="pl-left">
              <LogBand player={p} openDay={m.openDay} today={today} />
              <ClockBand player={p} />
            </div>
          ) : null}
          <PastSeasons finishes={data.pastSeasons} />
        </div>
      </div>
    </main>
  );
}

function Clan({
  data,
  fallback,
  fallbackTag,
}: {
  data: PlayerLoaderData;
  fallback: string;
  fallbackTag: string | null;
}) {
  const saved = fallback ? (
    fallbackTag ? (
      <a href={clanProfileLink(fallbackTag)}>{fallback}</a>
    ) : (
      <span>{fallback}</span>
    )
  ) : null;
  if (!data.liveClan) return saved;
  return (
    <Suspense fallback={saved}>
      <Await resolve={data.liveClan} errorElement={saved}>
        {(live) =>
          live?.clan ? (
            <a href={clanProfileLink(live.clan.tag)}>{live.clan.name}</a>
          ) : live ? null : (
            saved
          )
        }
      </Await>
    </Suspense>
  );
}

function LiveRank({ rank, tag }: { rank?: Promise<LiveRankRead | null>; tag: string }) {
  if (!rank) return null;
  return (
    <Suspense fallback={null}>
      <Await resolve={rank} errorElement={null}>
        {(r) =>
          r ? (
            <Link
              className="pl-rank"
              to={`/leaderboards/tracked?view=live&page=${Math.ceil(r.now / 50)}&player=${encodeURIComponent(tag)}`}
            >
              #{num(r.now)}
              {r.atReset !== null && r.atReset !== r.now ? (
                <span className={r.atReset > r.now ? "up" : "down"}>
                  {" "}
                  {r.atReset > r.now ? "▲" : "▼"}
                  {num(Math.abs(r.atReset - r.now))}
                </span>
              ) : null}
            </Link>
          ) : null
        }
      </Await>
    </Suspense>
  );
}

function TodayBand({ day }: { day: RankedDaySummary }) {
  const attacks = slotsOf(day.offenseEvents);
  const defenses = slotsOf(day.defenseEvents);
  const gain = day.offense.trophyGain ?? sum(day.offenseEvents);
  const loss = -(day.defense.trophyLoss ?? -sum(day.defenseEvents));
  const net = gain + loss;
  const left = 16 - attacks.length - defenses.length;
  return (
    <section className="band pl-today" aria-labelledby="pl-today-h">
      <div className="band-head">
        <h2 id="pl-today-h" className="t-title">
          {day.dayNumber ? `Day ${day.dayNumber}` : "Today"}
          <span className="pl-today-date"> {dayDate(day.start)}</span>
        </h2>
        <p className="t-small">
          {left > 0
            ? `${left} battle${left === 1 ? "" : "s"} to go`
            : "All 16 battles in"}
        </p>
      </div>
      <div className="pl-today-grid">
        <div className="pl-side">
          <p className="pl-side-top">
            <span className="pl-big up t-num">{signed(gain)}</span>
            <span className="t-label">from {attacks.length} of 8 attacks</span>
          </p>
          <Slots slots={attacks} side="attack" size="lg" />
        </div>
        <div className="pl-side">
          <p className="pl-side-top">
            <span className="pl-big down t-num">{signed(loss)}</span>
            <span className="t-label">from {defenses.length} of 8 defenses</span>
          </p>
          <Slots slots={defenses} side="defense" size="lg" />
        </div>
        <div className="pl-net">
          <span className={`pl-big t-num ${net >= 0 ? "" : "down"}`}>{signed(net)}</span>
          <span className="t-label">net so far</span>
        </div>
      </div>
    </section>
  );
}

function hitRate(stars: number[], count: number) {
  return count ? (stars[3] ?? 0) / count : null;
}

function pct(v: number | null) {
  return v === null ? "–" : `${Math.round(v * 100)}%`;
}

/** A side's battles split by stars: the 3-star part in its colour, the rest quiet. */
function StarSplit({
  label,
  side,
  tone,
}: {
  label: string;
  side: NonNullable<PlayerPage["battleStatistics"]>["season"]["attack"];
  tone: "up" | "down";
}) {
  const per = side.perBattle;
  return (
    <div className="pl-split" data-tone={tone}>
      <p className="pl-split-head">
        <b>{label}</b> <span className="t-num">{num(side.count)}</span>
        {per === null ? null : (
          <span className="t-small">
            {signed(Math.round((tone === "up" ? per : -per) * 10) / 10)} each
          </span>
        )}
      </p>
      <div className="pl-split-bar">
        {[3, 2, 1, 0].map((stars) => {
          const n = side.stars[stars] ?? 0;
          return n ? (
            <span
              key={stars}
              className={`m${stars}`}
              style={{ flexGrow: n }}
              data-stars={stars}
            >
              <b>{stars}★</b> {num(n)}
            </span>
          ) : null;
        })}
      </div>
      <p className="t-small pl-split-say">{starSentence(side, tone)}</p>
    </div>
  );
}

/** The split in words a Clasher says: "5 in 8 attacks triple". */
function starSentence(
  side: NonNullable<PlayerPage["battleStatistics"]>["season"]["attack"],
  tone: "up" | "down",
) {
  const three = side.stars[3] ?? 0;
  if (!side.count) return "";
  const share = three / side.count;
  // The nearest "N in 8": a day has 8 of each.
  const in8 = Math.round(share * 8);
  return tone === "up"
    ? `About ${in8} in 8 attacks triple.`
    : `About ${8 - in8} in 8 defenses hold under 3 stars.`;
}

function SeasonBand({ data, player }: { data: PlayerLoaderData; player: PlayerPage }) {
  const navigate = useNavigate();
  const location = useLocation();
  const path = canonicalPlayerPath(player.tag);
  const past = trackedSeasons(data.seasons);
  const menu = (
    <Form method="get" action={path} className="pl-season-menu">
      <label className="sr" htmlFor="pl-season">
        Season
      </label>
      <select
        id="pl-season"
        className="select"
        name="season"
        value={data.selectedSeason ?? ""}
        onChange={(e) => {
          const s = e.currentTarget.value;
          void navigate(s ? `${path}?season=${encodeURIComponent(s)}` : path, {
            state: location.state,
            replace: true,
          });
        }}
      >
        <option value="">This Season</option>
        {past.map((s) => (
          <option key={s.seasonId} value={s.seasonId}>
            {seasonDates(s)}
          </option>
        ))}
        {data.selectedSeason && !past.some((s) => s.seasonId === data.selectedSeason) ? (
          <option value={data.selectedSeason}>Earlier Season</option>
        ) : null}
      </select>
      <noscript>
        <button className="btn btn-sm" type="submit">
          Show
        </button>
      </noscript>
    </Form>
  );
  if (data.selectedSeason !== null)
    return (
      <PastSeason
        summary={data.historical}
        error={data.historicalError?.error.message ?? null}
        menu={menu}
        bounds={past.find((s) => s.seasonId === data.selectedSeason) ?? null}
      />
    );
  const stats = player.battleStatistics?.season ?? null;
  // Before the first finished day: one line and the Season menu, no empty section.
  if (stats && stats.daysSaved === 0 && !data.seasonsError)
    return (
      <div className="band is-empty pl-season-line">
        <p className="t-small">No finished Legend days yet this Season.</p>
        {menu}
      </div>
    );
  return (
    <section
      className={`band pl-season${stats && stats.daysSaved > 0 ? "" : " is-empty"}`}
      aria-labelledby="pl-season-h"
    >
      <div className="band-head">
        <h2 id="pl-season-h" className="t-title">
          This Season
        </h2>
        <div className="band-aside">{menu}</div>
      </div>
      {data.seasonsError ? (
        <Notice tone="bad">Season history could not be loaded.</Notice>
      ) : null}
      {stats && stats.daysSaved > 0 ? (
        <dl className="pl-stats">
          <div className="stat">
            <dt className="stat-k">Triple rate</dt>
            <dd className="stat-v">
              {pct(hitRate(stats.attack.stars, stats.attack.count))}
            </dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Won per day</dt>
            <dd className="stat-v up">
              {signed(
                stats.attack.perDay === null ? null : Math.round(stats.attack.perDay),
              )}
            </dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Lost per day</dt>
            <dd className="stat-v down">
              {signed(
                stats.defense.perDay === null ? null : -Math.round(stats.defense.perDay),
              )}
            </dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Held to 2★ or less</dt>
            <dd className="stat-v">
              {pct(
                stats.defense.count
                  ? 1 - (stats.defense.stars[3] ?? 0) / stats.defense.count
                  : null,
              )}
            </dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Days counted</dt>
            <dd className="stat-v">
              {stats.daysSaved}
              <span className="muted">/{stats.daysExpected}</span>
            </dd>
          </div>
        </dl>
      ) : null}
      {stats && stats.daysSaved > 0 ? (
        <div className="pl-splits">
          <StarSplit label="Attacks" side={stats.attack} tone="up" />
          <StarSplit label="Defenses" side={stats.defense} tone="down" />
          {stats.incomplete ||
          stats.daysSaved < stats.daysExpected ||
          stats.attack.disputed ||
          stats.defense.disputed ? (
            <p className="t-small">
              {[
                stats.incomplete || stats.daysSaved < stats.daysExpected
                  ? "Some battles may be missing."
                  : "",
                stats.attack.disputed || stats.defense.disputed
                  ? "Some results are reported differently by each side."
                  : "",
              ]
                .filter(Boolean)
                .join(" ")}
            </p>
          ) : null}
        </div>
      ) : (
        <p className="t-small">
          {stats
            ? "No finished Legend days yet this Season."
            : "Season numbers aren’t available right now."}
        </p>
      )}
    </section>
  );
}

function PastSeason({
  summary,
  error,
  menu,
  bounds,
}: {
  summary: HistoricalSeasonSummary | null;
  error: string | null;
  menu: React.ReactNode;
  bounds: SummarizedSeasonRef | null;
}) {
  const title = seasonDates(summary ?? bounds);
  const points: PathPoint[] = (summary?.dailyEntries ?? []).map((d) => ({
    key: d.start,
    label: dayDate(d.start),
    end: d.endTrophies,
    gain: d.attackGain,
    loss: d.defenseLoss === null ? null : -d.defenseLoss,
    net: d.netChange,
    rank: d.resetRank ?? null,
  }));
  // The official in-game placement, never Clash Lens's own board position.
  const rank = summary?.officialHistory?.finalPlacement ?? null;
  // A Season the player left or joined partway counts its Legend I days only;
  // one they left ends on the last Legend I total, with no final placement.
  const shape = summary?.source === "tracked_summary" ? summary.seasonShape : null;
  const partial = shape?.partial ? shape : null;
  const lastRun = partial?.runs.at(-1);
  const left = lastRun?.dropped ? lastRun : null;
  const end = left
    ? (partial?.lastLegendDay?.endTrophies ?? null)
    : (summary?.officialHistory?.eodTrophies ?? summary?.endTrophies ?? null);
  const coverage = !summary
    ? null
    : partial
      ? partial.legendDays.saved < partial.legendDays.expected
        ? `${partial.legendDays.expected} Legend I days, ${partial.legendDays.expected - partial.legendDays.saved} missing`
        : `${partial.legendDays.expected} Legend I ${partial.legendDays.expected === 1 ? "day" : "days"}`
      : summary.source === "tracked_summary" && summary.coverageState !== "complete"
        ? summary.daysObserved < summary.dayCount
          ? `${summary.dayCount - summary.daysObserved} of ${summary.dayCount} days missing`
          : `All ${summary.dayCount} days saved, not all confirmed`
        : null;
  const triple = summary?.attackCount
    ? (summary.attackStars["3"] ?? 0) / summary.attackCount
    : null;
  const held = summary?.defenseCount
    ? 1 - (summary.defenseStars["3"] ?? 0) / summary.defenseCount
    : null;
  return (
    <section className="band pl-season" aria-labelledby="pl-season-h">
      <div className="band-head">
        <h2 id="pl-season-h" className="t-title">
          {title}
        </h2>
        <div className="band-aside">{menu}</div>
      </div>
      {error ? <Notice tone="bad">{error}</Notice> : null}
      {summary ? (
        <>
          <dl className="pl-stats">
            <div className="stat">
              <dt className="stat-k">Finished</dt>
              <dd className={left || rank === null ? "stat-v" : "stat-v lg"}>
                {left
                  ? `Left Legend I after Day ${left.last}`
                  : rank === null
                    ? "Not published yet"
                    : `#${num(rank)}`}
              </dd>
            </div>
            <div className="stat">
              <dt className="stat-k">
                {left ? "Last Legend I trophies" : "Final trophies"}
              </dt>
              <dd className="stat-v lg">{num(end)}</dd>
            </div>
            <div className="stat">
              <dt className="stat-k">Triple rate</dt>
              <dd className="stat-v">{pct(triple)}</dd>
            </div>
            <div className="stat">
              <dt className="stat-k">Held to 2★ or less</dt>
              <dd className="stat-v">{pct(held)}</dd>
            </div>
            <div className="stat">
              <dt className="stat-k">Won / lost</dt>
              <dd className="stat-v pl-wl">
                <span className="up">{signed(summary.attackGain)}</span>{" "}
                <span className="down">
                  {signed(summary.defenseLoss === null ? null : -summary.defenseLoss)}
                </span>
              </dd>
            </div>
          </dl>
          {points.length > 1 ? (
            <div className="pl-past-path">
              <PathChart
                points={points}
                compareLabel={`Trophies at each Reset, ${title}`}
              />
            </div>
          ) : null}
          {coverage ? <p className="t-small">{coverage}</p> : null}
          {summary.daysMissing.length ? (
            <p className="t-small">
              Days without saved data: {summary.daysMissing.join(", ")}
            </p>
          ) : null}
          {summary.dailyEntries.length ? (
            <PastLog summary={summary} shape={shape} />
          ) : null}
        </>
      ) : !error ? (
        <p className="lede">No saved summary for this Season.</p>
      ) : null}
    </section>
  );
}

/** An ended Season's saved days, one row each; a row opens that day's battles. */
function PastLog({
  summary,
  shape,
}: {
  summary: HistoricalSeasonSummary;
  shape: HistoricalSeasonSummary["seasonShape"];
}) {
  const [params] = useSearchParams();
  // Days outside Legend I, or before sign-up, as one row each stretch.
  const gaps = shape?.partial ? logGaps(shape) : [];
  const rows = [
    ...summary.dailyEntries
      .filter((day) => !shape || !inGap(gaps, shape, day))
      .map((day) => ({ at: Date.parse(day.start), day, gap: null })),
    ...gaps.map((gap) => ({ at: gap.lastStart, day: null, gap })),
  ].sort((a, b) => b.at - a.at);
  const moves = rankMoves(summary.dailyEntries);
  // Totals the game's readings haven't proven yet: one line when most are,
  // a mark on each when only a few are.
  const unproven = (d: { endTrophies: number | null; eodState: string | null }) =>
    d.endTrophies !== null && d.eodState !== "accepted";
  const mostUnproven =
    summary.dailyEntries.filter(unproven).length > summary.dailyEntries.length / 2;
  // Each day's net change from a centre line, so the big days stand out.
  const max = Math.max(1, ...summary.dailyEntries.map((d) => Math.abs(d.netChange ?? 0)));
  const dayLink = (start: string) => {
    const next = new URLSearchParams(params);
    next.set("day", legendDayKey(start));
    return `?${next}`;
  };
  return (
    <div className="pl-past-log">
      {mostUnproven ? (
        <p className="t-small pl-past-note">
          End totals are provisional until a game reading proves them.
        </p>
      ) : null}
      <div className="pl-log-head t-small" aria-hidden="true">
        <span>Day</span>
        <span>Net change</span>
        <span className="r">Net</span>
        <span className="r">End</span>
        <span className="r">Place</span>
      </div>
      <ol className="pl-days">
        {rows.map(({ day, gap }) =>
          gap && shape ? (
            <li key={`gap-${gap.first}`} className="pl-gap t-small">
              {gapLabel(shape, gap)}
            </li>
          ) : day ? (
            <li key={day.start}>
              <Link className="pl-day-link" to={dayLink(day.start)}>
                <span className="pl-day-date">
                  <b>{dayDate(day.start)}</b>
                  <span className="t-small">
                    {day.dayNumber === null ? "" : `Day ${day.dayNumber}`}
                  </span>
                </span>
                <span className="pl-day-bars" aria-hidden="true">
                  {day.netChange ? (
                    <i
                      className={day.netChange > 0 ? "won" : "lost"}
                      style={{ width: `${(Math.abs(day.netChange) / max) * 50}%` }}
                    />
                  ) : null}
                </span>
                <span className="r">
                  <Delta value={day.netChange} />
                </span>
                <span className="r t-num pl-day-end">
                  {num(day.endTrophies)}
                  {!mostUnproven && unproven(day) ? (
                    <span className="pl-unsure" aria-label="provisional">
                      ?
                    </span>
                  ) : null}
                </span>
                <span className="r muted pl-day-place">
                  {day.resetRank ? `#${num(day.resetRank)}` : ""}
                  <PlaceMove
                    move={day.dayNumber === null ? undefined : moves.get(day.dayNumber)}
                  />
                </span>
              </Link>
            </li>
          ) : null,
        )}
      </ol>
    </div>
  );
}

function PlaceMove({ move }: { move?: number }) {
  if (!move) return null;
  return (
    <span
      className={`pl-move ${move > 0 ? "up" : "down"}`}
      aria-label={`${move > 0 ? "up" : "down"} ${num(Math.abs(move))} places`}
    >
      {move > 0 ? "+" : "−"}
      {num(Math.abs(move))}
    </span>
  );
}

function LogBand({
  player,
  openDay,
  today,
}: {
  player: PlayerPage;
  openDay: string | null;
  today: RankedDaySummary | null;
}) {
  const days = useMemo(() => {
    const byStart = new Map<string, RankedDaySummary>();
    for (const d of [
      ...player.recentDays,
      ...player.seasonDays,
      ...(player.currentDay ? [player.currentDay] : []),
    ])
      byStart.set(d.start, d);
    return [...byStart.values()].sort(
      (a, b) => Date.parse(b.start) - Date.parse(a.start),
    );
  }, [player]);
  // A linked day further back than the first eight opens the whole list.
  const [showAll, setShowAll] = useState(
    () => days.findIndex((d) => legendDayKey(d.start) === openDay) >= 8,
  );
  const shown = showAll ? days : days.slice(0, 8);
  if (!days.length) return null;
  return (
    <section className="band pl-log" aria-labelledby="pl-log-h">
      <div className="band-head">
        <h2 id="pl-log-h" className="t-title">
          Day by day
        </h2>
        <MedalKey />
      </div>
      <div className="pl-log-head t-small" aria-hidden="true">
        <span>Day</span>
        <span className="pl-tiles-head">
          <span>Attacks, stars won</span>
          <span>Defenses, stars against</span>
        </span>
        <span className="r">Net</span>
        <span className="r">End</span>
        <span className="r">Place</span>
      </div>
      <ol className="pl-days">
        {shown.map((d) => (
          <DayRow
            key={d.start}
            day={d}
            before={days[days.indexOf(d) + 1]?.resetRank ?? null}
            open={openDay === legendDayKey(d.start)}
            live={today?.start === d.start}
            units={player.armyUnits}
          />
        ))}
      </ol>
      {days.length > 8 ? (
        <button
          type="button"
          className="btn btn-quiet"
          onClick={() => setShowAll(!showAll)}
        >
          {showAll ? "Show fewer days" : `Show all ${days.length} days`}
        </button>
      ) : null}
    </section>
  );
}

/** When this player's battles land, from the same days as the log. */
function ClockBand({ player }: { player: PlayerPage }) {
  const days = new Map<string, RankedDaySummary>();
  for (const d of [
    ...player.recentDays,
    ...player.seasonDays,
    ...(player.currentDay ? [player.currentDay] : []),
  ])
    days.set(d.start, d);
  const all = [...days.values()];
  const attacks = all.flatMap((d) => d.offenseEvents.map((e) => e.battleTimestamp));
  const defenses = all.flatMap((d) => d.defenseEvents.map((e) => e.battleTimestamp));
  // Too few battles say nothing about a habit.
  if (attacks.length < 16) return null;
  return (
    <section className="band pl-clock" aria-labelledby="pl-clock-h">
      <div className="band-head">
        <h2 id="pl-clock-h" className="t-title">
          Battle clock
        </h2>
        <p className="t-small">Last {all.length} days, hour by hour</p>
      </div>
      <BattleClock attacks={attacks} defenses={defenses} />
    </section>
  );
}

function DayRow({
  day,
  before,
  open,
  live,
  units,
}: {
  day: RankedDaySummary;
  before: number | null;
  open: boolean;
  live: boolean;
  units?: PlayerPage["armyUnits"];
}) {
  const gain = day.offense.trophyGain ?? sum(day.offenseEvents);
  const lossAbs = day.defense.trophyLoss ?? -sum(day.defenseEvents);
  const end = resetTotal(day);
  // An ended day's net is the game's, or unknown; never made up from its battles.
  // Today's is its battles so far, once there are any.
  const battles = day.offenseEvents.length + day.defenseEvents.length;
  const net = day.trophyChange ?? (live && battles > 0 ? gain - lossAbs : null);
  const uncertain = day.state === "Uncertain" || day.state === "Partial";
  return (
    <li id={`day-${legendDayKey(day.start)}`}>
      <details className="pl-day" open={open}>
        <summary>
          <span className="pl-day-date">
            <b>{dayDate(day.start)}</b>
            <span className="t-small">
              {live ? "today" : day.dayNumber ? `Day ${day.dayNumber}` : ""}
            </span>
          </span>
          <span className="pl-day-tiles">
            <StarTiles events={day.offenseEvents} side="attack" />
            <StarTiles events={day.defenseEvents} side="defense" />
          </span>
          <span className="r">
            {net === null ? (
              <span className="t-small muted">Unknown</span>
            ) : (
              <Delta value={net} />
            )}
            {uncertain ? (
              <span
                className="pl-unsure"
                data-tip="Not yet proven by a game reading"
                aria-label="not yet proven"
                tabIndex={0}
              >
                ?
              </span>
            ) : null}
          </span>
          <span className="r t-num pl-day-end">{live ? "" : num(end)}</span>
          <span className="r muted pl-day-place">
            {day.resetRank ? `#${num(day.resetRank)}` : ""}
            {day.resetRank && before && before !== day.resetRank ? (
              <span
                className={`pl-move ${before > day.resetRank ? "up" : "down"}`}
                aria-label={`${before > day.resetRank ? "up" : "down"} ${num(Math.abs(before - day.resetRank))} places`}
              >
                {before > day.resetRank ? "+" : "−"}
                {num(Math.abs(before - day.resetRank))}
              </span>
            ) : null}
          </span>
        </summary>
        <div className="pl-battles">
          <BattleList
            title="Attacks"
            events={day.offenseEvents}
            side="attack"
            day={legendDayKey(day.start)}
            units={units}
          />
          <BattleList
            title="Defenses"
            events={day.defenseEvents}
            side="defense"
            day={legendDayKey(day.start)}
            units={units}
          />
        </div>
      </details>
    </li>
  );
}

/** A linked day outside this Season's log, such as an ended Season's, shown on its own. */
function PastDay({
  day,
  battles,
  units,
}: {
  day: string;
  battles: RankedDaySummary | undefined;
  units?: PlayerPage["armyUnits"];
}) {
  return (
    <section className="band pl-pastday" aria-labelledby="pl-pastday-h">
      <h2 id="pl-pastday-h" className="t-title">
        Battles on {dayDate(day)}
      </h2>
      {battles ? (
        <div className="pl-battles">
          <BattleList
            title="Attacks"
            events={battles.offenseEvents}
            side="attack"
            day={day}
            units={units}
          />
          <BattleList
            title="Defenses"
            events={battles.defenseEvents}
            side="defense"
            day={day}
            units={units}
          />
        </div>
      ) : (
        <p className="lede">
          Attacks and defenses from this day are no longer shown here.
        </p>
      )}
    </section>
  );
}

function BattleList({
  title,
  events,
  side,
  day,
  units,
}: {
  title: string;
  events: RankedBattleEvent[];
  side: "attack" | "defense";
  day: string;
  units?: PlayerPage["armyUnits"];
}) {
  const sorted = [...events].sort(
    (a, b) => Date.parse(a.battleTimestamp) - Date.parse(b.battleTimestamp),
  );
  return (
    <div className="pl-blist">
      <h3 className="t-label">
        {title} {events.length}/8
      </h3>
      {sorted.length === 0 ? (
        <p className="t-small">None saved.</p>
      ) : (
        <ol>
          {sorted.map((e) => (
            <Battle key={e.battleId} e={e} side={side} day={day} units={units} />
          ))}
        </ol>
      )}
    </div>
  );
}

/** One battle: the result leads; the opponent's name opens the same battle in their log; the army is a tap away. */
function Battle({
  e,
  side,
  day,
  units,
}: {
  e: RankedBattleEvent;
  side: "attack" | "defense";
  day: string;
  units?: PlayerPage["armyUnits"];
}) {
  const [open, setOpen] = useState(false);
  const opponent = e.opponent.name ?? e.opponent.tag;
  const theirLog = `${playerPath(e.opponent.tag)}?day=${day}#battle-${encodeURIComponent(e.battleId)}`;
  return (
    <li id={`battle-${e.battleId}`} className={`pl-battle battle-row battle-row-${side}`}>
      <Clock className="t-small" iso={e.battleTimestamp} />
      <Link
        className="ellipsis"
        to={theirLog}
        title={e.opponent.tag}
        aria-label={`${opponent}: their Legend log for ${dayDate(day)}`}
      >
        <bdi>{opponent}</bdi>
      </Link>
      <Stars count={e.stars} />
      <span className="t-small r">{e.destructionPercentage}%</span>
      <span className={`r t-num ${side === "attack" ? "up" : "down"}`}>
        {signed(e.trophyChange)}
      </span>
      {e.armyShareCode ? (
        <button
          type="button"
          className="icon-btn sm"
          aria-expanded={open}
          aria-controls={`army-${e.battleId}`}
          aria-label={open ? "Hide army" : "Show army"}
          data-tip={open ? "Hide army" : "Army"}
          data-tip-side="left"
          onClick={() => setOpen(!open)}
        >
          <Icon name={open ? "up" : "down"} size={16} />
        </button>
      ) : (
        <span />
      )}
      {e.armyShareCode && open ? (
        <div className="pl-army" id={`army-${e.battleId}`}>
          <ArmyDrawing code={e.armyShareCode} names={units ?? {}} />
          <a
            className="btn btn-sm"
            href={copyArmyLink(e.armyShareCode)}
            target="_blank"
            rel="noopener noreferrer"
            aria-label="Copy this army in the game"
          >
            Copy army
          </a>
        </div>
      ) : null}
    </li>
  );
}

/** Each ended Season's global place as a bar: longer is higher, on a scale of
 *  powers of ten (Top 1,000 to Top 10,000 is one step, as is 10,000 to
 *  100,000), so a #1,815 and a #2,006,190 both read. The best finish is gold. */
function FinishBars({ list }: { list: PastSeasonFinish[] }) {
  const ranks = list.map((f) => f.globalRank).filter((r): r is number => !!r);
  const worst = Math.max(10, ...ranks);
  // The scale ends one power of ten past the lowest finish shown.
  const floor = Math.log10(worst) + 1;
  const best = ranks.length ? Math.min(...ranks) : null;
  const len = (r: number) => `${Math.max(0.04, 1 - Math.log10(r) / floor) * 100}%`;
  return (
    <ol className="pl-finishes">
      {list.map((f) => (
        <li key={f.seasonId} className={f.globalRank === best ? "best" : undefined}>
          <span className="t-small pl-fin-when">
            {f.seasonStart ? seasonDates(f) : f.seasonId}
          </span>
          <span className="pl-fin-bar" aria-hidden="true">
            {f.globalRank ? <i style={{ width: len(f.globalRank) }} /> : null}
          </span>
          <span className="t-num pl-fin-rank">
            {f.globalRank ? `#${num(f.globalRank)}` : "–"}
          </span>
          <span className="t-num pl-fin-tr">{num(f.trophies)}</span>
        </li>
      ))}
    </ol>
  );
}

function PastSeasons({ finishes }: { finishes?: Promise<PastSeasonFinish[] | null> }) {
  if (!finishes) return null;
  return (
    <Suspense fallback={null}>
      <Await resolve={finishes} errorElement={null}>
        {(list) =>
          list && list.length ? (
            <section className="band pl-pastseasons" aria-labelledby="pl-ps-h">
              <div className="band-head">
                <h2 id="pl-ps-h" className="t-title">
                  Older finishes
                </h2>
                <p className="t-small">
                  Official global places. Longer bar, better place.
                </p>
              </div>
              <FinishBars list={list} />
            </section>
          ) : null
        }
      </Await>
    </Suspense>
  );
}

function LookupView({
  data,
  lookup,
  timedOut,
}: {
  data: PlayerLoaderData;
  lookup: PlayerLookup | null;
  timedOut: boolean;
}) {
  if (data.requestedTag === null)
    return (
      <main id="main-content" tabIndex={-1}>
        <div className="wrap gate">
          <h1 className="t-display">Player not found</h1>
          <p className="lede">That isn’t a player tag. Check it and try again.</p>
          <p className="gate-actions">
            <Link className="btn btn-sky" to="/search">
              Search for a player
            </Link>
          </p>
        </div>
      </main>
    );
  const explanation =
    lookup?.state === "tracking"
      ? lookupExplanation(lookup.reason, lookup.profile?.name)
      : null;
  const message = lookup
    ? (explanation ??
      (timedOut && (lookup.state === "checking" || lookup.state === "tracking")
        ? "The check is taking longer than expected. It may still be running."
        : lookupMessage(lookup)))
    : "We could not confirm whether this player is tracked.";
  const tag = data.requestedTag;
  return (
    <main id="main-content" tabIndex={-1} className="pl">
      <Sky hero>
        <header className="wrap pl-hero">
          <div className="pl-id">
            <h1 className="t-display pl-name">{lookup?.profile?.name || tag}</h1>
            <p className="pl-sub">
              <span>{tag}</span>
              {lookup?.profile?.clan ? <span>{lookup.profile.clan}</span> : null}
            </p>
          </div>
          {lookup?.profile ? (
            <div className="pl-score">
              <TrophyStep
                value={
                  <span className="pl-trophies">{num(lookup.profile.trophies)}</span>
                }
              >
                <span>trophies</span>
              </TrophyStep>
            </div>
          ) : null}
          <div className="pl-tools">
            <Link
              className="icon-btn"
              to={addToGroupPath(tag)}
              aria-label="Add to a watchlist"
              data-tip="Add to watchlist"
            >
              <Icon name="bookmark" />
            </Link>
            <a
              className="icon-btn"
              href={playerProfileLink(tag)}
              aria-label="Open in Clash of Clans"
              data-tip="Open in game"
              data-tip-side="left"
            >
              <Icon name="external" />
            </a>
          </div>
        </header>
      </Sky>
      <div className="wrap pl-body">
        <section className="pl-lookup" aria-label="Player lookup" aria-live="polite">
          <p className="t-title">{message}</p>
          {lookup &&
          (explanation || lookup.state === "checking" || lookup.state === "tracking") ? (
            <a className="btn" href={canonicalPlayerPath(tag)}>
              {explanation ? "Check again" : "Check progress"}
            </a>
          ) : lookup && (lookup.state === "failed" || lookup.state === "unknown") ? (
            <a className="btn" href={`${canonicalPlayerPath(tag)}?retry=1`}>
              Try again
            </a>
          ) : lookup?.state === "not_found" ? (
            <Form method="get" action="/search" className="pl-again">
              <label className="sr" htmlFor="pl-again">
                Search again
              </label>
              <input id="pl-again" className="input" name="q" defaultValue={tag} />
              <input type="hidden" name="recheck" value="1" />
              <button className="btn" type="submit">
                Search
              </button>
            </Form>
          ) : null}
        </section>
        {data.error && !(lookup && data.error.error.code === "missing") ? (
          <Notice tone="bad">{data.error.error.message}</Notice>
        ) : null}
        <PastSeasons finishes={data.pastSeasons} />
      </div>
    </main>
  );
}
