import { Suspense, useMemo, useState } from "react";
import { Await, Form, Link, useLoaderData, useLocation, useNavigate, type ShouldRevalidateFunctionArgs } from "react-router";
import type { HistoricalSeasonSummary, PastSeasonFinish, PlayerLookup, PlayerPage, RankedBattleEvent, RankedDaySummary, SummarizedSeasonRef } from "../lib/contracts";
import type { PlayerLoaderData } from "../routes/player";
import type { LiveRankRead } from "../components/PlayerHeading";
import { pageMeta } from "../lib/blog";
import { copyArmyLink, clanProfileLink, playerProfileLink } from "../lib/game-links";
import { lookupExplanation, lookupMessage, newestPlayer, playerLookupView, explainsNoResults } from "../lib/player-lookup-text";
import { addToGroupPath, canonicalPlayerPath } from "../lib/player-tag";
import { refreshInProgress } from "../components/RefreshProgress";
import { seasonDates } from "../lib/season-end";
import { Sky } from "../ui/sky";
import { PathChart, Slots, type PathPoint, type Slot } from "../ui/charts";
import { Icon } from "../ui/icons";
import { Delta, Notice, Stars, ago, clock, dayDate, num, playerPath, signed } from "../ui/parts";
import { usePlayerModel, legendDayKey } from "./player-model";
import "./player.css";

export { loader } from "./data/player.server";

export function meta({ loaderData }: { loaderData?: PlayerLoaderData }) {
  const tag = loaderData?.requestedTag;
  if (!tag || !loaderData.origin) return [{ title: "Player not found · Clash Lens" }];
  const player = newestPlayer(loaderData.refreshStatus, loaderData);
  const { trackedPlayer, lookup } = playerLookupView(player?.tag === tag ? player : null, loaderData.lookup, explainsNoResults(loaderData.lookup));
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

export function shouldRevalidate({ currentUrl, nextUrl, defaultShouldRevalidate }: ShouldRevalidateFunctionArgs) {
  return currentUrl.search !== nextUrl.search || defaultShouldRevalidate;
}

/** A day's trophies at its closing Reset, before the automatic defense loss. */
function resetTotal(day: RankedDaySummary): number | null {
  return day.displayEnd?.before_reset ?? day.displayEnd?.after_reset ?? null;
}

function slotsOf(events: RankedBattleEvent[]): Slot[] {
  return [...events]
    .sort((a, b) => Date.parse(a.battleTimestamp) - Date.parse(b.battleTimestamp))
    .map((e) => ({ trophies: e.trophyChange, stars: e.stars, label: `${e.opponent.name ?? e.opponent.tag}: ${e.stars}★ ${e.destructionPercentage}% ${signed(e.trophyChange)}` }));
}

/** Up to 28 recent Legend days, oldest first, across a Season start. */
function recentPath(player: PlayerPage, liveTrophies: number | null, today: RankedDaySummary | null): PathPoint[] {
  const byStart = new Map<string, RankedDaySummary>();
  for (const day of [...player.recentDays, ...player.seasonDays, ...(player.currentDay ? [player.currentDay] : [])]) byStart.set(day.start, day);
  const days = [...byStart.values()].sort((a, b) => Date.parse(a.start) - Date.parse(b.start)).slice(-28);
  return days.map((day, i) => {
    const live = today !== null && day.start === today.start;
    const prev = days[i - 1];
    return {
      key: day.start,
      label: dayDate(day.start),
      end: live ? liveTrophies : resetTotal(day),
      gain: day.offense.trophyGain ?? sum(day.offenseEvents),
      loss: -(day.defense.trophyLoss ?? -sum(day.defenseEvents)),
      net: day.trophyChange ?? (day.displayEnd && day.startTrophies != null && resetTotal(day) != null ? resetTotal(day)! - day.startTrophies : null),
      rank: day.resetRank ?? null,
      live,
      seasonStart: !!prev && (day.dayNumber === 1 || (prev.seasonId !== null && day.seasonId !== null && prev.seasonId !== day.seasonId)),
      note: live ? "so far today" : undefined,
    };
  });
}

function sum(events: RankedBattleEvent[]) {
  return events.reduce((t, e) => t + e.trophyChange, 0);
}

export default function PlayerRoute() {
  const data = useLoaderData() as unknown as PlayerLoaderData;
  return <PlayerView key={data.requestedTag ?? "none"} data={data} />;
}

function PlayerView({ data }: { data: PlayerLoaderData }) {
  const m = usePlayerModel(data);
  const location = useLocation();
  const back = (location.state as { back?: { to: string; label: string } } | null)?.back;

  if (m.trackedPlayer === null) return <LookupView data={data} lookup={m.lookup} timedOut={m.lookupWait === "exhausted"} />;

  const p = m.trackedPlayer;
  const pending = m.seasonExpired || !!p.profile.seasonResetPending;
  const refreshPath = `/resources/players/${encodeURIComponent(p.tag)}/refresh`;
  const refreshError = m.refreshFailure ?? data.refreshError;
  const refreshing = refreshInProgress(m.visibleStatus, refreshError !== null) || m.refreshFetcher.state !== "idle";
  const today = pending ? null : m.today;
  const points = pending ? [] : recentPath(p, p.profile.trophies, today);

  return (
    <main id="main-content" tabIndex={-1} className="pl">
      <Sky>
        <header className="wrap pl-hero">
          {back ? (
            <Link className="crumbs" to={back.to}>
              <Icon name="left" size={18} /> {back.label}
            </Link>
          ) : null}
          <div className="pl-id">
            <h1 className="t-display pl-name">{p.profile.name || p.tag}</h1>
            <p className="pl-sub">
              <span>{p.tag}</span>
              <Clan data={data} fallback={p.profile.clan} fallbackTag={p.profile.clanTag ?? null} />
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
              <>
                <span className="pl-trophies t-num">{num(p.profile.trophies)}</span>
                <span className="pl-score-sub">
                  <LiveRank rank={data.liveRank} tag={p.tag} />
                  {today ? (
                    <span>
                      <Delta value={today.trophyChange ?? sum(today.offenseEvents) + sum(today.defenseEvents)} /> today
                    </span>
                  ) : null}
                </span>
              </>
            )}
          </div>
          <div className="pl-tools">
            <span className="t-small">updated {ago(p.profile.freshness.observedAt, m.now) ?? "recently"}</span>
            <m.refreshFetcher.Form method="post" action={refreshPath}>
              <input type="hidden" name="idempotencyKey" value={data.noJsIdempotencyKey} readOnly />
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
                  m.startRefresh({ idempotencyKey: data.noJsIdempotencyKey }, refreshPath);
                }}
              >
                <Icon name="refresh" />
              </button>
            </m.refreshFetcher.Form>
            <Link className="icon-btn" to={addToGroupPath(p.tag)} aria-label="Add to a watchlist" data-tip="Add to watchlist">
              <Icon name="bookmark" />
            </Link>
            <a className="icon-btn" href={playerProfileLink(p.tag)} aria-label="Open in Clash of Clans" data-tip="Open in game" data-tip-side="left">
              <Icon name="external" />
            </a>
          </div>
        </header>
      </Sky>

      <div className="wrap pl-body">
        {refreshError ? <Notice tone="bad">{refreshError.error.message}</Notice> : null}
        {m.visibleStatus && m.visibleStatus.state !== "complete" && refreshing ? (
          <p className="t-small" role="status">
            Asking Clash of Clans for this player’s newest battles…
          </p>
        ) : null}
        {data.lookupError ? <Notice tone="bad">{data.lookupError.error.message}</Notice> : null}
        {p.profile.notFoundAt ? <Notice>Clash of Clans did not find this tag at its latest check.</Notice> : null}

        {today ? <TodayBand day={today} /> : null}

        {data.selectedSeason === null && points.length > 1 ? (
          <section className="band pl-path" aria-labelledby="pl-path-h">
            <div className="band-head">
              <h2 id="pl-path-h" className="t-title">
                Last {points.length} days
              </h2>
              <p className="t-small pl-key">
                <span className="k k-ink" /> trophies at each Reset <span className="k k-grass" /> won <span className="k k-ruby" /> lost
              </p>
            </div>
            <PathChart points={points} />
          </section>
        ) : null}

        <SeasonBand data={data} player={p} />

        <div className="pl-lower">
          {data.selectedSeason === null ? <LogBand player={p} openDay={m.openDay} today={today} /> : <div />}
          <PastSeasons finishes={data.pastSeasons} />
        </div>
      </div>
    </main>
  );
}

function Clan({ data, fallback, fallbackTag }: { data: PlayerLoaderData; fallback: string; fallbackTag: string | null }) {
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
        {(live) => (live?.clan ? <a href={clanProfileLink(live.clan.tag)}>{live.clan.name}</a> : live ? null : saved)}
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
            <Link className="pl-rank" to={`/leaderboards/tracked?view=live&page=${Math.ceil(r.now / 50)}&player=${encodeURIComponent(tag)}`}>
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
        <p className="t-small">{left > 0 ? `${left} battle${left === 1 ? "" : "s"} to go` : "All 16 battles in"}</p>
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

function SeasonBand({ data, player }: { data: PlayerLoaderData; player: PlayerPage }) {
  const navigate = useNavigate();
  const location = useLocation();
  const path = canonicalPlayerPath(player.tag);
  const past = data.seasons
    .filter((s) => s.source === "tracked_summary")
    .sort((a, b) => Date.parse(b.seasonStart ?? "0") - Date.parse(a.seasonStart ?? "0"));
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
          void navigate(s ? `${path}?season=${encodeURIComponent(s)}` : path, { state: location.state, replace: true });
        }}
      >
        <option value="">This Season</option>
        {past.map((s) => (
          <option key={s.seasonId} value={s.seasonId}>
            {seasonDates(s)}
          </option>
        ))}
        {data.selectedSeason && !past.some((s) => s.seasonId === data.selectedSeason) ? <option value={data.selectedSeason}>Earlier Season</option> : null}
      </select>
      <noscript>
        <button className="btn btn-sm" type="submit">
          Show
        </button>
      </noscript>
    </Form>
  );
  if (data.selectedSeason !== null)
    return <PastSeason summary={data.historical} error={data.historicalError?.error.message ?? null} menu={menu} bounds={past.find((s) => s.seasonId === data.selectedSeason) ?? null} />;
  const stats = player.battleStatistics?.season ?? null;
  return (
    <section className="band pl-season" aria-labelledby="pl-season-h">
      <div className="band-head">
        <h2 id="pl-season-h" className="t-title">
          This Season
        </h2>
        <div className="band-aside">{menu}</div>
      </div>
      {data.seasonsError ? <Notice tone="bad">Season history could not be loaded.</Notice> : null}
      {stats && stats.daysSaved > 0 ? (
        <dl className="pl-stats">
          <div className="stat">
            <dt className="stat-k">Triple rate</dt>
            <dd className="stat-v">{pct(hitRate(stats.attack.stars, stats.attack.count))}</dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Won per day</dt>
            <dd className="stat-v up">{signed(stats.attack.perDay === null ? null : Math.round(stats.attack.perDay))}</dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Lost per day</dt>
            <dd className="stat-v down">{signed(stats.defense.perDay === null ? null : -Math.round(stats.defense.perDay))}</dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Held to 2★ or less</dt>
            <dd className="stat-v">{pct(stats.defense.count ? 1 - (stats.defense.stars[3] ?? 0) / stats.defense.count : null)}</dd>
          </div>
          <div className="stat">
            <dt className="stat-k">Days counted</dt>
            <dd className="stat-v">
              {stats.daysSaved}
              <span className="muted">/{stats.daysExpected}</span>
            </dd>
          </div>
        </dl>
      ) : (
        <p className="lede">No finished Legend days yet this Season.</p>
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
  const rank = summary?.officialHistory?.finalPlacement ?? summary?.finalRank ?? null;
  const end = summary?.officialHistory?.eodTrophies ?? summary?.endTrophies ?? null;
  const triple = summary?.attackCount ? (summary.attackStars["3"] ?? 0) / summary.attackCount : null;
  const held = summary?.defenseCount ? 1 - (summary.defenseStars["3"] ?? 0) / summary.defenseCount : null;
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
              <dd className="stat-v lg">{rank ? `#${num(rank)}` : "–"}</dd>
            </div>
            <div className="stat">
              <dt className="stat-k">Final trophies</dt>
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
              <dd className="stat-v">
                <span className="up">{signed(summary.attackGain)}</span> <span className="down">{signed(summary.defenseLoss === null ? null : -summary.defenseLoss)}</span>
              </dd>
            </div>
          </dl>
          {points.length > 1 ? (
            <div className="pl-past-path">
              <PathChart points={points} compareLabel={`Trophies at each Reset, ${title}`} />
            </div>
          ) : null}
          {summary.daysMissing.length ? <p className="t-small">Days without saved data: {summary.daysMissing.join(", ")}</p> : null}
        </>
      ) : !error ? (
        <p className="lede">No saved summary for this Season.</p>
      ) : null}
    </section>
  );
}

function LogBand({ player, openDay, today }: { player: PlayerPage; openDay: string | null; today: RankedDaySummary | null }) {
  const days = useMemo(() => {
    const byStart = new Map<string, RankedDaySummary>();
    for (const d of [...player.recentDays, ...player.seasonDays, ...(player.currentDay ? [player.currentDay] : [])]) byStart.set(d.start, d);
    return [...byStart.values()].sort((a, b) => Date.parse(b.start) - Date.parse(a.start));
  }, [player]);
  const [showAll, setShowAll] = useState(false);
  const shown = showAll ? days : days.slice(0, 8);
  const max = Math.max(1, ...days.map((d) => Math.max(d.offense.trophyGain ?? 0, d.defense.trophyLoss ?? 0)));
  if (!days.length) return null;
  return (
    <section className="band pl-log" aria-labelledby="pl-log-h">
      <div className="band-head">
        <h2 id="pl-log-h" className="t-title">
          Day by day
        </h2>
        <p className="t-small">Open a day for its battles</p>
      </div>
      <div className="pl-log-head t-small" aria-hidden="true">
        <span>Day</span>
        <span>Won and lost</span>
        <span className="r">Net</span>
        <span className="r">End</span>
        <span className="r">Place</span>
      </div>
      <ol className="pl-days">
        {shown.map((d) => (
          <DayRow key={d.start} day={d} max={max} open={openDay === legendDayKey(d.start)} live={today?.start === d.start} units={player.armyUnits} />
        ))}
      </ol>
      {days.length > 8 ? (
        <button type="button" className="btn btn-quiet" onClick={() => setShowAll(!showAll)}>
          {showAll ? "Show fewer days" : `Show all ${days.length} days`}
        </button>
      ) : null}
    </section>
  );
}

function DayRow({ day, max, open, live }: { day: RankedDaySummary; max: number; open: boolean; live: boolean; units?: PlayerPage["armyUnits"] }) {
  const gain = day.offense.trophyGain ?? sum(day.offenseEvents);
  const lossAbs = day.defense.trophyLoss ?? -sum(day.defenseEvents);
  const end = resetTotal(day);
  const net = day.trophyChange ?? (end !== null && day.startTrophies != null ? end - day.startTrophies : gain - lossAbs);
  const uncertain = day.state === "Uncertain" || day.state === "Partial";
  return (
    <li id={`day-${legendDayKey(day.start)}`}>
      <details className="pl-day" open={open}>
        <summary>
          <span className="pl-day-date">
            <b>{dayDate(day.start)}</b>
            <span className="t-small">{live ? "today" : day.dayNumber ? `Day ${day.dayNumber}` : ""}</span>
          </span>
          <span className="pl-day-bars" aria-hidden="true">
            <i className="won" style={{ width: `${(gain / max) * 50}%` }} />
            <i className="lost" style={{ width: `${(lossAbs / max) * 50}%` }} />
          </span>
          <span className="r">
            <Delta value={net} />
            {uncertain ? <span className="pl-unsure" data-tip="Not yet proven by a game reading" aria-label="not yet proven" tabIndex={0}>?</span> : null}
          </span>
          <span className="r t-num pl-day-end">{live ? "" : num(end)}</span>
          <span className="r muted">{day.resetRank ? `#${num(day.resetRank)}` : ""}</span>
        </summary>
        <div className="pl-battles">
          <BattleList title="Attacks" events={day.offenseEvents} side="attack" />
          <BattleList title="Defenses" events={day.defenseEvents} side="defense" />
        </div>
      </details>
    </li>
  );
}

function BattleList({ title, events, side }: { title: string; events: RankedBattleEvent[]; side: "attack" | "defense" }) {
  const sorted = [...events].sort((a, b) => Date.parse(a.battleTimestamp) - Date.parse(b.battleTimestamp));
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
            <li key={e.battleId} id={`battle-${e.battleId}`} className="pl-battle">
              <span className="t-small">{clock(e.battleTimestamp)}</span>
              <Link className="ellipsis" to={playerPath(e.opponent.tag)}>
                {e.opponent.name ?? e.opponent.tag}
              </Link>
              <Stars count={e.stars} />
              <span className="t-small r">{e.destructionPercentage}%</span>
              <span className={`r t-num ${side === "attack" ? "up" : "down"}`}>{signed(e.trophyChange)}</span>
              {e.armyShareCode ? (
                <a className="icon-btn sm" href={copyArmyLink(e.armyShareCode)} aria-label="Copy this army in the game" data-tip="Copy army" data-tip-side="left">
                  <Icon name="copy" size={16} />
                </a>
              ) : (
                <span />
              )}
            </li>
          ))}
        </ol>
      )}
    </div>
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
                <p className="t-small">Official global results</p>
              </div>
              <ol className="pl-finishes">
                {list.map((f) => (
                  <li key={f.seasonId}>
                    <span className="t-small">{f.seasonStart ? seasonDates(f) : f.seasonId}</span>
                    <span className="t-num pl-fin-rank">{f.globalRank ? `#${num(f.globalRank)}` : "–"}</span>
                    <span className="t-num">{num(f.trophies)}</span>
                  </li>
                ))}
              </ol>
            </section>
          ) : null
        }
      </Await>
    </Suspense>
  );
}

function LookupView({ data, lookup, timedOut }: { data: PlayerLoaderData; lookup: PlayerLookup | null; timedOut: boolean }) {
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
  const explanation = lookup?.state === "tracking" ? lookupExplanation(lookup.reason, lookup.profile?.name) : null;
  const message = lookup
    ? (explanation ??
      (timedOut && (lookup.state === "checking" || lookup.state === "tracking") ? "The check is taking longer than expected. It may still be running." : lookupMessage(lookup)))
    : "We could not confirm whether this player is tracked.";
  const tag = data.requestedTag;
  return (
    <main id="main-content" tabIndex={-1} className="pl">
      <Sky>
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
              <span className="pl-trophies t-num">{num(lookup.profile.trophies)}</span>
            </div>
          ) : null}
          <div className="pl-tools">
            <Link className="icon-btn" to={addToGroupPath(tag)} aria-label="Add to a watchlist" data-tip="Add to watchlist">
              <Icon name="bookmark" />
            </Link>
            <a className="icon-btn" href={playerProfileLink(tag)} aria-label="Open in Clash of Clans" data-tip="Open in game" data-tip-side="left">
              <Icon name="external" />
            </a>
          </div>
        </header>
      </Sky>
      <div className="wrap pl-body">
        <section className="pl-lookup" aria-label="Player lookup" aria-live="polite">
          <p className="t-title">{message}</p>
          {lookup && (explanation || lookup.state === "checking" || lookup.state === "tracking") ? (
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
        {data.error && !(lookup && data.error.error.code === "missing") ? <Notice tone="bad">{data.error.error.message}</Notice> : null}
        <PastSeasons finishes={data.pastSeasons} />
      </div>
    </main>
  );
}
