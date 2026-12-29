import { useEffect, useRef } from "react";
import {
  data,
  Form,
  Link,
  useLoaderData,
  useLocation,
  useNavigate,
  type LoaderFunctionArgs,
} from "react-router";
import { moveFocusWithArrows } from "../components/ArrowKeys";
import { useBackState } from "../components/BackLink";
import {
  LeaderboardSearch,
  RANKINGS_PAGE_SIZE,
  RankingsViews,
  TrophyMark,
} from "../components/LeaderboardShared";
import { LocalTimestamp } from "../components/Provenance";
import { publicPageMeta } from "../lib/blog";
import { formatCount } from "../lib/number-format";
import { canonicalPlayerPath } from "../lib/player-tag";
import type { MyFinish, SeasonFinals, SeasonFinalsRef } from "../lib/season-finals";
import { seasonDates } from "../lib/season-end";
import { MAX_SEARCH_QUERY_LENGTH } from "../lib/validation";
import { getMyFinishes, getSeasonFinals } from "../services/season-finals.server";
import "../leaderboard-search.css";
import "../season-summary.css";
import "../season-finals.css";
import type { Route } from "./+types/season-finals";

const PATH = "/leaderboards/tracked/finals";

function finalsUrl(season: string, at: { page: number; q?: string } | { rank: number }) {
  const query = new URLSearchParams({ season });
  if ("rank" in at) query.set("rank", String(at.rank));
  else query.set("page", String(at.page));
  if ("q" in at && at.q) query.set("q", at.q);
  return `${PATH}?${query.toString()}`;
}

export function meta({ matches }: Route.MetaArgs) {
  return publicPageMeta(matches, {
    path: PATH,
    title: "End of Season Leaderboard",
    description:
      "The game's official global Legend League final standings, Season by Season.",
  });
}

type Mine = { players: MyFinish[] } | { failed: true } | null;

async function viewerFinishes(request: Request, season: string): Promise<Mine> {
  const { isAccountNotFoundError, readLoginIdentity } =
    await import("../server/actions.server");
  try {
    const { getWebsiteConfig } = await import("../server/config.server");
    const identity = await readLoginIdentity(request, getWebsiteConfig());
    return identity && { players: await getMyFinishes(identity, season) };
  } catch (cause) {
    return isAccountNotFoundError(cause) ? null : { failed: true };
  }
}

function positive(value: string | null): number | null {
  if (value === null) return null;
  if (!/^[1-9][0-9]{0,6}$/.test(value)) throw new Response(null, { status: 422 });
  return Number(value);
}

export async function loader({ request }: LoaderFunctionArgs) {
  const query = new URL(request.url).searchParams;
  const season = query.get("season");
  if (season !== null && !/^[0-9]{1,11}$/.test(season))
    throw new Response(null, { status: 422 });
  const search = (query.get("q") ?? "").trim();
  if (search.length > MAX_SEARCH_QUERY_LENGTH || search.includes("\0"))
    throw new Response(null, { status: 422 });
  const rank = positive(query.get("rank"));
  const page = rank
    ? Math.ceil(rank / RANKINGS_PAGE_SIZE)
    : (positive(query.get("page")) ?? 1);
  const { PythonApiError } = await import("../services/python-response.server");
  const missing = (cause: unknown) =>
    cause instanceof PythonApiError && cause.status === 404;
  let finals: SeasonFinals;
  let pastEnd = false;
  try {
    finals = await getSeasonFinals(season, page, RANKINGS_PAGE_SIZE, search).catch(
      (cause) => {
        if (!missing(cause) || page === 1) throw cause;
        pastEnd = true;
        return getSeasonFinals(season, 1, RANKINGS_PAGE_SIZE, search);
      },
    );
  } catch (cause) {
    if (missing(cause)) throw new Response(null, { status: 404 });
    return { finals: null, mine: null, rank, query: search, pastEnd: false };
  }
  const shown = finals.season;
  const mine = shown?.published ? await viewerFinishes(request, shown.seasonId) : null;
  pastEnd &&= !!shown?.published;
  return data(
    { finals, mine, rank, query: search, pastEnd },
    { status: pastEnd ? 404 : 200 },
  );
}

export function headers() {
  return { "Cache-Control": "private, no-store" };
}

function FinalsMenu({
  seasons,
  season,
  typedSearch,
}: {
  seasons: SeasonFinalsRef[];
  season: SeasonFinalsRef;
  typedSearch: () => string;
}) {
  const navigate = useNavigate();
  const listed = seasons.some(({ seasonId }) => seasonId === season.seasonId)
    ? seasons
    : [season, ...seasons];
  return (
    <Form method="get" action={PATH} className="season-menu">
      <label className="filter-field">
        <span className="sr-only">Season</span>
        <select
          name="season"
          value={season.seasonId}
          onChange={(event) => {
            void navigate(
              finalsUrl(event.currentTarget.value, { page: 1, q: typedSearch() }),
            );
          }}
        >
          {listed.map((one) => (
            <option key={one.seasonId} value={one.seasonId}>
              {seasonDates(one)}
              {one.published ? "" : " (not available)"}
            </option>
          ))}
        </select>
      </label>
      <noscript>
        <button type="submit">Show Season</button>
      </noscript>
    </Form>
  );
}

function MyFinishes({
  mine,
  season,
}: {
  mine: NonNullable<Mine>;
  season: SeasonFinalsRef;
}) {
  if ("players" in mine && mine.players.length === 0) return null;
  const label = (tag: string, name: string | null) => {
    const shared =
      "players" in mine && mine.players.filter((one) => one.name === name).length > 1;
    return (
      <>
        <bdi title={tag}>{name ?? tag}</bdi>
        {name && shared ? <span className="my-finish-tag">{tag}</span> : null}
      </>
    );
  };
  return (
    <section className="my-finishes" aria-labelledby="my-finishes-title">
      <h2 id="my-finishes-title">My finishes</h2>
      {"failed" in mine ? (
        <p role="status">Couldn’t load your finishes. Try again in a moment.</p>
      ) : (
        <ul>
          {mine.players.map(({ tag, name, finish }) => (
            <li key={tag}>
              {finish ? (
                <Link
                  className="my-finish"
                  to={finalsUrl(season.seasonId, { rank: finish.rank })}
                  preventScrollReset
                >
                  {label(tag, name)}
                  <span className="my-finish-result">
                    <strong>
                      <span className="sr-only">Rank </span>#{formatCount(finish.rank)}
                    </strong>
                    <span>
                      <TrophyMark />
                      {formatCount(finish.trophies)}
                      <span className="sr-only"> trophies</span>
                    </span>
                  </span>
                </Link>
              ) : (
                <div className="my-finish">
                  {label(tag, name)}
                  <span className="my-finish-absent">Not in this list</span>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function SeasonFinalsRoute() {
  const { finals, mine, rank, query, pastEnd } = useLoaderData<typeof loader>();
  const location = useLocation();
  const backState = useBackState("End of Season Leaderboard");
  const picked = useRef<HTMLTableRowElement>(null);
  const board = useRef<HTMLElement>(null);
  const searchField = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (rank === null || !picked.current) return;
    picked.current.focus({ preventScroll: true });
    picked.current.scrollIntoView({ block: "center", inline: "nearest" });
    if (board.current) board.current.dataset.still = "";
  }, [rank, location.key]);
  const season = finals?.season ?? null;
  const myTags = new Set(
    mine && "players" in mine ? mine.players.map(({ tag }) => tag) : [],
  );
  const listed = finals && season?.published && !pastEnd ? { ...finals, season } : null;
  const first = listed ? (listed.page - 1) * RANKINGS_PAGE_SIZE + 1 : 0;
  const range = listed
    ? `${formatCount(first)}–${formatCount(Math.min(first + RANKINGS_PAGE_SIZE - 1, listed.lastRank))}`
    : null;
  const total = (
    <span className="standings-total"> of {formatCount(listed?.lastRank ?? null)}</span>
  );
  const pageStep = (step: "prev" | "next") => {
    const arrow = step === "prev" ? "‹" : "›";
    const label = step === "prev" ? "Previous page" : "Next page";
    const to = (listed?.page ?? 1) + (step === "prev" ? -1 : 1);
    return listed && to >= 1 && to <= listed.pageCount ? (
      <Link
        className="button button-secondary"
        rel={step}
        aria-label={label}
        title={label}
        to={finalsUrl(listed.season.seasonId, { page: to })}
      >
        {arrow}
      </Link>
    ) : (
      <span className="button button-secondary" aria-hidden="true">
        {arrow}
      </span>
    );
  };

  return (
    <main id="main-content" tabIndex={-1} className="page-shell rankings-page">
      <header className="page-hero rankings-header">
        <h1 id="leaderboard-title">End of Season Leaderboard</h1>
        {season ? (
          <p className="rankings-date">
            Official global standings, ended <LocalTimestamp value={season.seasonEnd} />
          </p>
        ) : null}
      </header>
      <div className="rankings-controls">
        {listed ? null : <RankingsViews view="finals" />}
        {finals && season ? (
          <FinalsMenu
            seasons={finals.seasons}
            season={season}
            typedSearch={() => searchField.current?.value ?? query}
          />
        ) : null}
        {mine && season ? <MyFinishes mine={mine} season={season} /> : null}
        {listed ? (
          <LeaderboardSearch
            title="Find a player"
            formLabel="Find a player in this Season"
            hidden={{ season: listed.season.seasonId }}
            placeholder="Name or #tag"
            query={query}
            field={searchField}
            search={listed.search}
            resultUrl={({ rank }) => finalsUrl(listed.season.seasonId, { rank })}
            noMatch={`No players in this Season’s list match “${query}”.`}
          />
        ) : null}
      </div>

      {listed ? (
        <section
          ref={board}
          className="standings-board open-board"
          aria-labelledby="standings-table-title"
          onPointerMove={(event) => {
            if (event.movementX || event.movementY)
              delete event.currentTarget.dataset.still;
          }}
        >
          <div className="standings-toolbar">
            <RankingsViews view="finals" />
            <h2 id="standings-table-title">
              <span className="standings-word">Ranks </span>
              {range}
              {total}
            </h2>
            {listed.pageCount > 1 ? (
              <nav aria-label="Previous and next page" className="standings-steps">
                {pageStep("prev")}
                {pageStep("next")}
              </nav>
            ) : null}
          </div>
          <div
            aria-label="End of Season Leaderboard table"
            className="table-wrap tracked-leaderboard-viewport"
            role="region"
            tabIndex={0}
            onKeyDown={(event) => moveFocusWithArrows(event, ".leaderboard-row")}
          >
            <table
              aria-label="End of Season Leaderboard"
              className="data-table leaderboard-table"
            >
              <thead>
                <tr>
                  <th scope="col" className="rank-cell">
                    Rank
                  </th>
                  <th scope="col" className="player-cell">
                    Player
                  </th>
                  <th scope="col" className="clan-cell">
                    Tag
                  </th>
                  <th scope="col" className="trophy-cell">
                    Trophies
                  </th>
                </tr>
              </thead>
              <tbody>
                {listed.entries.map((entry) => {
                  const you = myTags.has(entry.tag);
                  const isPicked = entry.rank === rank;
                  const name = <bdi>{entry.name ?? entry.tag}</bdi>;
                  return (
                    <tr
                      key={entry.rank}
                      className="leaderboard-row"
                      data-you={you || undefined}
                      data-selected={isPicked ? "true" : undefined}
                      data-podium-rank={entry.rank <= 3 ? entry.rank : undefined}
                      ref={isPicked ? picked : undefined}
                      tabIndex={isPicked || !entry.hasPage ? -1 : undefined}
                    >
                      <td className="rank-cell">
                        <span className="rank-mark">{formatCount(entry.rank)}</span>
                      </td>
                      <th scope="row" className="player-cell">
                        <span className="player-id">
                          {entry.hasPage ? (
                            <Link
                              className="player-name"
                              to={canonicalPlayerPath(entry.tag)}
                              state={backState}
                            >
                              {name}
                            </Link>
                          ) : (
                            <span className="player-name">{name}</span>
                          )}
                          {you ? <span className="you-badge">You</span> : null}
                        </span>
                        <span className="player-sub">
                          <span className="player-clan">{entry.tag}</span>
                        </span>
                      </th>
                      <td className="clan-cell">{entry.tag}</td>
                      <td className="trophy-cell">
                        <TrophyMark />
                        <strong>{formatCount(entry.trophies)}</strong>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {listed.pageCount > 1 ? (
            <nav aria-label="Leaderboard pages" className="standings-pagination">
              {pageStep("prev")}
              <span className="standings-range">
                {range}
                {total}
              </span>
              {pageStep("next")}
            </nav>
          ) : null}
        </section>
      ) : (
        <div className="empty-state" role={finals ? undefined : "alert"}>
          {!finals ? (
            <>
              <h2>End of Season Leaderboard unavailable</h2>
              <p>We couldn’t load the final standings. Try again in a moment.</p>
              <Link
                className="button secondary"
                to={location.pathname + location.search}
                reloadDocument
              >
                Try again
              </Link>
            </>
          ) : !season ? (
            <h2>No final standings saved yet</h2>
          ) : pastEnd ? (
            <>
              <h2>This list has no such page</h2>
              <p>Its last rank is {formatCount(finals.lastRank)}.</p>
              <Link
                className="button secondary"
                to={finalsUrl(season.seasonId, { page: 1 })}
              >
                Go to page 1
              </Link>
            </>
          ) : (
            <>
              <h2>Final standings not available</h2>
              <p>
                Clash Lens has no official list for this Season yet, so it can’t say who
                finished where.
              </p>
            </>
          )}
        </div>
      )}
    </main>
  );
}
