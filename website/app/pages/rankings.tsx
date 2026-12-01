import { Suspense, useEffect, useRef } from "react";
import { Await, Form, Link, data, useLoaderData, useLocation, useNavigate, useNavigation, type LoaderFunctionArgs } from "react-router";
import type { SnapshotSelector, TrackedLeaderboard, TrackedPlayerEntry } from "../lib/contracts";
import { getTrackedLeaderboard } from "../services/leaderboard.server";
import { loader as boardLoader } from "./data/rankings.server";
import { publicPageMeta } from "../lib/blog";
import type { Route } from "./+types/rankings";
import { useSeasonReread } from "../components/SeasonReread";
import { Sky } from "../ui/sky";
import { DayBars } from "../ui/charts";
import { Icon } from "../ui/icons";
import { Delta, IconLink, Notice, ago, dayDate, num, playerPath, useNow } from "../ui/parts";
import "./rankings.css";

export function meta({ location, matches }: Route.MetaArgs) {
  const query = new URLSearchParams(location.search);
  const season = query.get("season");
  const day = query.get("day");
  return publicPageMeta(matches, {
    path: boardUrl(
      query.get("view") === "daily" ? "daily" : "live",
      Number(query.get("page")) || 1,
      season && day ? { officialSeasonId: season, dayNumber: Number(day) } : undefined,
    ),
    title: "Legend League rankings",
    description: "Live and daily trophy rankings of the Legend I players Clash Lens tracks.",
  });
}

export function headers() {
  return { "Cache-Control": "no-store" };
}

const PAGE = 50;
/** The places the ladder marks. */
const LADDER = [1, 10, 50, 100, 200, 500, 1000, 2000, 5000, 10000];
type Rung = { top: number; trophies: number };

async function readLadder(): Promise<Rung[]> {
  const reads = await Promise.all(
    LADDER.map((top) =>
      getTrackedLeaderboard(1, "live", top - 1)
        .then((board) => {
          const entry = board.entries[0];
          return entry && entry.rank === top ? { top, trophies: entry.trophies } : null;
        })
        .catch(() => null),
    ),
  );
  return reads.filter((rung): rung is Rung => rung !== null);
}

export async function loader(args: LoaderFunctionArgs) {
  const result = await boardLoader(args);
  if (result && typeof result === "object" && "init" in result && "data" in result) {
    const wrapped = result as unknown as { data: Record<string, unknown>; init: ResponseInit };
    return data({ ...wrapped.data, ladder: null }, wrapped.init);
  }
  const board = result as Exclude<typeof result, { init: unknown }>;
  const ladder = board.view === "live" && board.leaderboard ? readLadder() : null;
  ladder?.catch(() => undefined);
  return { ...board, ladder };
}

type Plain<T> = T extends { data: infer D; init: unknown } ? D : T;
type LoaderData = Plain<Awaited<ReturnType<typeof boardLoader>>> & { ladder: Promise<Rung[]> | null };

function boardUrl(view: "live" | "daily", page: number, selector?: SnapshotSelector | null) {
  const q = new URLSearchParams({ view });
  if (view === "daily" && selector) {
    q.set("season", selector.officialSeasonId);
    q.set("day", String(selector.dayNumber));
  }
  q.set("page", String(page));
  return `/leaderboards/tracked?${q}`;
}

function rankUrl(tag: string, rank: number) {
  return `${boardUrl("live", Math.ceil(rank / PAGE))}&player=${encodeURIComponent(tag)}`;
}

export default function Rankings() {
  const d = useLoaderData() as unknown as LoaderData;
  const navigate = useNavigate();
  const navigation = useNavigation();
  const location = useLocation();
  const now = useNow();
  const board = d.leaderboard as TrackedLeaderboard | null;
  const live = d.view === "live";
  useEffect(() => {
    if (d.latestDailyUrl) navigate(d.latestDailyUrl, { replace: true, preventScrollReset: true });
  }, [d.latestDailyUrl, navigate]);
  const expired = useSeasonReread(board?.generatedAt, !!board?.seasonResetPending, live, false, board?.calendar?.season_end);
  const entries = expired ? [] : (board?.entries ?? []);
  const focusRow = useRef<HTMLTableRowElement>(null);
  useEffect(() => {
    focusRow.current?.scrollIntoView({ block: "center" });
    focusRow.current?.focus({ preventScroll: true });
  }, [d.focusTag, d.focusRank]);

  const newest = board?.sourceObservations?.newestObservedAt ?? board?.provenance.observedAt ?? null;
  const daily = board?.daily ?? null;
  const first = entries[0]?.rank ?? (board ? (board.page - 1) * PAGE + 1 : 1);
  const last = entries.at(-1)?.rank ?? first;
  const showToday = entries.some((e) => e.todayChange !== null);
  const showDays = entries.some((e) => e.recentDays.some((r) => r.trophyChange !== null));
  const showMove = entries.some((e) => e.resetRank !== null);
  const busy = navigation.state === "loading" && navigation.location?.pathname === location.pathname;

  return (
    <main id="main-content" tabIndex={-1} className="rk">
      <Sky>
        <div className="wrap rk-head">
          <nav className="switch" aria-label="Board">
            <Link to={boardUrl("live", 1)} aria-current={live ? "page" : undefined}>
              Live
            </Link>
            <Link to={boardUrl("daily", 1)} aria-current={!live ? "page" : undefined}>
              At Reset
            </Link>
          </nav>
          <div className="rk-title">
            {live ? (
              <h1 className="t-display">Rankings</h1>
            ) : (
              <div className="rk-day">
                <IconLink
                  icon="left"
                  label="Earlier day"
                  to={daily?.previousSnapshot ? boardUrl("daily", 1, daily.previousSnapshot) : "#"}
                  aria-disabled={!daily?.previousSnapshot}
                />
                <h1 className="t-display">
                  Day {daily?.dayNumber ?? "–"}
                  <span className="rk-day-date"> {dayDate(daily?.resetAt ? new Date(Date.parse(daily.resetAt) - 864e5).toISOString() : null)}</span>
                </h1>
                <IconLink
                  icon="right"
                  label="Later day"
                  to={daily?.nextSnapshot ? boardUrl("daily", 1, daily.nextSnapshot) : "#"}
                  aria-disabled={!daily?.nextSnapshot}
                />
              </div>
            )}
            <p className="rk-meta">
              {board ? (
                <>
                  <span>
                    <b>{num(board.totalEntries)}</b> players
                  </span>
                  {live ? (
                    <span>updated {ago(newest, now) ?? "recently"}</span>
                  ) : (
                    <span>board at the {daily ? dayDate(daily.resetAt) : ""} 05:00 UTC Reset</span>
                  )}
                  {live && board.calendar ? (
                    <span>
                      Day {board.calendar.day_number} of {board.calendar.day_count}
                    </span>
                  ) : null}
                </>
              ) : null}
            </p>
          </div>
          {live ? (
            <Form method="get" className="rk-find" role="search">
              <input type="hidden" name="view" value="live" />
              <input type="hidden" name="page" value="1" />
              <label className="sr" htmlFor="rk-q">
                Find a name, tag or rank on the board
              </label>
              <input
                id="rk-q"
                className="input"
                name="q"
                defaultValue={d.query}
                placeholder="Name, #tag or rank"
                autoComplete="off"
                enterKeyHint="search"
              />
              <button className="icon-btn" type="submit" aria-label="Find" data-tip="Find">
                <Icon name="search" />
              </button>
            </Form>
          ) : null}
        </div>
      </Sky>

      <div className="wrap">
        {d.error ? <Notice tone="bad">{d.error.error.message}</Notice> : null}
        {d.pageUnavailableUrl ? (
          <div className="empty">
            <p className="t-title">{d.focusRank ? `No place ${num(d.focusRank)} on this board.` : "This page is past the end of the board."}</p>
            <Link className="btn" to={d.pageUnavailableUrl}>
              Go to the top
            </Link>
          </div>
        ) : null}

        {d.search ? <SearchHits search={d.search} query={d.query} /> : null}

        <div className="rk-grid">
        {live && d.ladder && board && entries.length ? (
          <aside className="rk-side">
          <Suspense fallback={<div className="ladder ladder-wait" aria-hidden="true" />}>
            <Await resolve={d.ladder} errorElement={null}>
              {(rungs: Rung[]) => <Ladder rungs={rungs} entries={entries} me={d.me} />}
            </Await>
          </Suspense>
          </aside>
        ) : null}

        {board ? (
          <section className="rk-board" aria-labelledby="rk-board-h" aria-busy={busy}>
            <div className="rk-board-head">
              <h2 id="rk-board-h" className="t-title">
                {num(first)}–{num(last)}
              </h2>
              <div className="rk-board-tools">
                {d.me && live ? (
                  <Link className="btn btn-sm" to={rankUrl(d.me.tag, d.me.rank)}>
                    You, #{num(d.me.rank)}
                  </Link>
                ) : null}
                <Pager board={board} live={live} />
              </div>
            </div>
            {entries.length === 0 ? (
              <div className="empty">
                <p className="t-title">{expired ? "A new Season started." : "No standings yet."}</p>
                <p className="lede">{expired ? "The board fills as players play their first battles." : "Check back after the next update."}</p>
              </div>
            ) : (
              <table className={`rk-table${busy ? " busy" : ""}`}>
                <caption className="sr">
                  {live ? "Live" : `Day ${daily?.dayNumber}`} rankings, places {first} to {last}
                </caption>
                <thead>
                  <tr>
                    <th scope="col" className="c-rank">
                      Place
                    </th>
                    <th scope="col" className="c-who">
                      Player
                    </th>
                    {showDays ? (
                      <th scope="col" className="c-days">
                        Last 7 days
                      </th>
                    ) : null}
                    {showToday ? (
                      <th scope="col" className="c-today">
                        Today
                      </th>
                    ) : null}
                    <th scope="col" className="c-gap">
                      Behind
                    </th>
                    <th scope="col" className="c-tr">
                      Trophies
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map((entry, i) => {
                    const above = i > 0 ? entries[i - 1] : null;
                    const focused = d.focusTag === entry.tag || d.focusRank === entry.rank;
                    const mine = d.me?.tag === entry.tag;
                    return (
                      <Row
                        key={entry.tag}
                        entry={entry}
                        gap={above ? above.trophies - entry.trophies : null}
                        focused={focused}
                        mine={mine}
                        rowRef={focused ? focusRow : undefined}
                        showDays={showDays}
                        showToday={showToday}
                        showMove={showMove}
                        newestMs={newest ? Date.parse(newest) : null}
                        now={now}
                        backTo={location.pathname + location.search}
                      />
                    );
                  })}
                </tbody>
              </table>
            )}
            {entries.length ? (
              <div className="rk-foot">
                <Pager board={board} live={live} />
                <Form method="get" className="rk-goto">
                  <input type="hidden" name="view" value={live ? "live" : "daily"} />
                  {!live && daily ? (
                    <>
                      <input type="hidden" name="season" value={daily.officialSeasonId} />
                      <input type="hidden" name="day" value={daily.dayNumber} />
                    </>
                  ) : null}
                  <label className="t-label" htmlFor="rk-rank">
                    Go to place
                  </label>
                  <input id="rk-rank" className="input" name="rank" inputMode="numeric" pattern="[0-9]*" placeholder={num(first + PAGE * 2)} />
                  <button className="icon-btn" type="submit" aria-label="Go" data-tip="Go">
                    <Icon name="right" />
                  </button>
                </Form>
              </div>
            ) : null}
          </section>
        ) : null}
        </div>
        {!board && !d.error && !d.pageUnavailableUrl ? (
          <div className="empty">
            <p className="t-title">Rankings could not be read.</p>
            <a className="btn" href={location.pathname + location.search}>
              Try again
            </a>
          </div>
        ) : null}
      </div>
    </main>
  );
}

function Pager({ board, live }: { board: TrackedLeaderboard; live: boolean }) {
  const sel = board.daily ?? undefined;
  return (
    <nav className="rk-pager" aria-label="Pages">
      <IconLink icon="left" label="Previous 50" to={board.hasPrevious ? boardUrl(live ? "live" : "daily", board.page - 1, sel) : "#"} aria-disabled={!board.hasPrevious} />
      <span className="t-label">
        Page {num(board.page)} of {num(board.pageCount)}
      </span>
      <IconLink icon="right" label="Next 50" tipSide="left" to={board.hasNext ? boardUrl(live ? "live" : "daily", board.page + 1, sel) : "#"} aria-disabled={!board.hasNext} />
    </nav>
  );
}

function Row({
  entry,
  gap,
  focused,
  mine,
  rowRef,
  showDays,
  showToday,
  showMove,
  newestMs,
  now,
  backTo,
}: {
  entry: TrackedPlayerEntry;
  gap: number | null;
  focused: boolean;
  mine: boolean;
  rowRef?: React.RefObject<HTMLTableRowElement | null>;
  showDays: boolean;
  showToday: boolean;
  showMove: boolean;
  newestMs: number | null;
  now: number | null;
  backTo: string;
}) {
  const navigate = useNavigate();
  const href = playerPath(entry.tag);
  const stale = newestMs !== null && newestMs - Date.parse(entry.freshness.observedAt) > 600_000;
  const moved = entry.resetRank === null ? null : entry.resetRank - entry.rank;
  return (
    <tr
      ref={rowRef}
      tabIndex={focused ? -1 : undefined}
      className={`${focused ? "is-focus" : ""}${mine ? " is-me" : ""}${entry.rank <= 3 ? " is-top" : ""}`}
      aria-label={focused ? `Selected player ${entry.name}, place ${entry.rank}` : undefined}
      onClick={(e) => {
        if ((e.target as HTMLElement).closest("a, button") || window.getSelection()?.toString()) return;
        navigate(href, { state: { back: { to: backTo, label: "Rankings" } } });
      }}
    >
      <td className="c-rank">
        <span className="rk-rank t-num">{num(entry.rank)}</span>
        {showMove ? (
          <span className={`rk-move ${moved === null ? "" : moved > 0 ? "up" : moved < 0 ? "down" : ""}`}>
            {moved === null ? "new" : moved === 0 ? "" : `${moved > 0 ? "▲" : "▼"}${Math.abs(moved)}`}
            <span className="sr">{moved === null ? " not ranked at Reset" : moved === 0 ? "" : ` places since Reset`}</span>
          </span>
        ) : null}
      </td>
      <td className="c-who">
        <span className="who">
          <Link className="who-name" to={href} state={{ back: { to: backTo, label: "Rankings" } }} prefetch="intent">
            {entry.name || entry.tag}
            {mine ? <span className="rk-you"> · you</span> : null}
          </Link>
          <span className="t-tag ellipsis">
            {entry.tag}
            {entry.clan ? ` · ${entry.clan}` : ""}
          </span>
        </span>
      </td>
      {showDays ? (
        <td className="c-days">
          <DayBars
            days={entry.recentDays.map((r) => ({ key: r.start, value: r.trophyChange, label: dayDate(r.start) }))}
            scale={320}
          />
        </td>
      ) : null}
      {showToday ? (
        <td className="c-today">
          <Delta value={entry.todayChange} empty="" />
        </td>
      ) : null}
      <td className="c-gap">
        {gap === null ? "" : gap === 0 ? <span className="muted">tied</span> : <span className="muted">{num(gap)}</span>}
      </td>
      <td className="c-tr">
        <span className="t-num rk-tr">{num(entry.trophies)}</span>
        {stale ? (
          <span className="rk-stale" data-tip={`Updated ${ago(entry.freshness.observedAt, now) ?? "earlier"}`} data-tip-side="left" tabIndex={0} aria-label={`Updated ${ago(entry.freshness.observedAt, now) ?? "earlier"}`}>
            <Icon name="clock" size={14} />
          </span>
        ) : null}
      </td>
    </tr>
  );
}

function SearchHits({ search, query }: { search: NonNullable<LoaderData["search"]>; query: string }) {
  if (!search.results.length)
    return (
      <div className="rk-hits">
        <p className="t-heading">Nobody on the board matches “{query}”.</p>
        <Link className="btn btn-quiet" to={`/search?q=${encodeURIComponent(query)}`}>
          Search all players
        </Link>
      </div>
    );
  return (
    <section className="rk-hits" aria-label={`Matches for ${query}`}>
      <p className="t-label">
        {search.results.length}
        {search.hasMore ? "+" : ""} on the board match “{query}”
      </p>
      <ul>
        {search.results.map((r) => (
          <li key={r.tag}>
            <Link to={rankUrl(r.tag, r.rank)}>
              <span className="t-num">#{num(r.rank)}</span>
              <span className="who">
                <span className="who-name">{r.name}</span>
                <span className="t-tag">{r.tag}</span>
              </span>
              <span className="t-num">{num(r.trophies)}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Trophies needed for each place, as one curve: places on a log scale
 *  from 1st to 10,000th, so the steep parts show where places are expensive.
 *  This page's places are the gold stretch. */
function Ladder({ rungs, entries, me }: { rungs: Rung[]; entries: TrackedPlayerEntry[]; me: { tag: string; rank: number } | null }) {
  if (rungs.length < 3) return null;
  const maxRank = Math.max(...rungs.map((r) => r.top), entries.at(-1)!.rank);
  const lx = (rank: number) => (Math.log10(rank) / Math.log10(maxRank)) * 100;
  const all = [...rungs.map((r) => r.trophies), entries[0].trophies, entries.at(-1)!.trophies];
  const lo = Math.min(...all);
  const hi = Math.max(...all);
  const ly = (t: number) => 100 - ((t - lo) / Math.max(1, hi - lo)) * 100;
  const pts = [...rungs].sort((a, b) => a.top - b.top);
  const page = entries.filter((_, i) => i === 0 || i === entries.length - 1 || i % 5 === 0);
  const mine = me ? entries.find((e) => e.tag === me.tag) : undefined;
  return (
    <figure className="ladder" aria-labelledby="ladder-cap">
      <figcaption id="ladder-cap" className="ladder-cap">
        <span className="t-title">Price of a place</span>
        <span className="t-small">
          Trophies at each place now. Places {num(entries[0].rank)}–{num(entries.at(-1)!.rank)} in gold.
        </span>
      </figcaption>
      <div className="ladder-plot">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <polyline className="ladder-line" points={pts.map((r) => `${lx(r.top)},${ly(r.trophies)}`).join(" ")} />
          <polyline className="ladder-page" points={page.map((e) => `${lx(e.rank)},${ly(e.trophies)}`).join(" ")} />
        </svg>
        {pts.map((r) => (
          <div key={r.top} className={`ladder-pt${[1, 10, 100, 1000, 10000].includes(r.top) ? " major" : ""}`} style={{ left: `${lx(r.top)}%`, top: `${ly(r.trophies)}%` }}>
            <span className="ladder-tr">{num(r.trophies)}</span>
          </div>
        ))}
        {mine ? <div className="ladder-me" style={{ left: `${lx(mine.rank)}%`, top: `${ly(mine.trophies)}%` }} /> : null}
        <div className="ladder-x" aria-hidden="true">
          {pts.map((r) => (
            <span key={r.top} className={[1, 10, 100, 1000, 10000].includes(r.top) ? "major" : ""} style={{ left: `${lx(r.top)}%` }}>
              {r.top === 1 ? "1st" : num(r.top)}
            </span>
          ))}
        </div>
      </div>
      <table className="sr">
        <caption>Trophies at each place</caption>
        <tbody>
          {pts.map((r) => (
            <tr key={r.top}>
              <th scope="row">Place {r.top}</th>
              <td>{r.trophies}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
