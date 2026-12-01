import { Form, Link, useSearchParams } from "react-router";
import type { TrackedLeaderboard, WebsiteErrorResponse } from "../lib/contracts";
import { Sky } from "../ui/sky";
import { RangeMeter, Slots, type Slot } from "../ui/charts";
import { Delta, Notice, ago, num, playerPath, useNow } from "../ui/parts";
import { useSeasonReread } from "../components/SeasonReread";
import { SuggestField } from "../ui/suggest";
import { moveFocusWithArrows } from "../components/ArrowKeys";

export interface FrontData {
  kind: "signed-out";
  loginAvailable: boolean;
  dashboardEnabled: boolean;
  leaderboard: TrackedLeaderboard | null;
  error: WebsiteErrorResponse | null;
}

const SAMPLE_ATTACKS: Slot[] = [
  { trophies: 40, stars: 3 },
  { trophies: 40, stars: 3 },
  { trophies: 32, stars: 2 },
  { trophies: 40, stars: 3 },
  { trophies: 40, stars: 3 },
  { trophies: 16, stars: 1 },
];
const SAMPLE_DEFENSES: Slot[] = [
  { trophies: -16, stars: 1 },
  { trophies: -32, stars: 2 },
  { trophies: 0, stars: 0 },
  { trophies: -40, stars: 3 },
  { trophies: -16, stars: 1 },
];

type Entry = TrackedLeaderboard["entries"][number];

/** The two leaders, big, with the gap between them. */
function Race({ first, second }: { first: Entry; second: Entry }) {
  const gap = first.trophies - second.trophies;
  return (
    <div className="fp-race">
      <Link to={playerPath(first.tag)} prefetch="intent" className="fp-leader">
        <span className="fp-rank t-num">{first.rank}</span>
        <span className="ellipsis fp-name">{first.name}</span>
        <span className="t-num fp-big">{num(first.trophies)}</span>
      </Link>
      <Link to={playerPath(second.tag)} prefetch="intent" className="fp-chaser">
        <span className="fp-rank t-num">{second.rank}</span>
        <span className="ellipsis fp-name">{second.name}</span>
        <span className="t-num fp-big">{num(second.trophies)}</span>
        <span className="fp-gap">
          {gap === 0 ? "Level on trophies" : `${num(gap)} behind`}
        </span>
      </Link>
    </div>
  );
}

export function FrontPage({ data }: { data: FrontData }) {
  const [params] = useSearchParams();
  const now = useNow();
  // At a Season Reset, last Season's totals are withheld while the new Season is read.
  const expired = useSeasonReread(
    data.leaderboard?.generatedAt,
    !!data.leaderboard?.seasonResetPending,
    true,
    false,
    data.leaderboard?.calendar?.season_end,
  );
  const board = expired ? null : data.leaderboard;
  const newest =
    board?.sourceObservations?.newestObservedAt ??
    board?.entries[0]?.freshness.observedAt ??
    null;
  const top = board?.entries.slice(0, 10) ?? [];
  // The race for first leads the page, beside the search.
  const race = !expired && top.length >= 2;
  return (
    <main id="main-content" tabIndex={-1} className="fp">
      <Sky hero>
        <div className="wrap fp-hero">
          <div className="fp-lead">
            {params.get("saved") === "logout" ? (
              <p className="fp-flash">You’re signed out.</p>
            ) : null}
            {params.get("logout") === "unrecorded" ? (
              <p className="fp-flash">
                Signed out on this device. Sign out again to end other sessions.
              </p>
            ) : null}
            <h1 className="t-display fp-title">Legend League, live.</h1>
            <p className="lede fp-proof">
              {board ? (
                <>
                  <b>{num(board.totalEntries)}</b> players tracked, every battle counted.
                  Updated {ago(newest, now) ?? "recently"}.
                </>
              ) : (
                "Every Legend League battle, counted."
              )}
            </p>
            {race ? <Race first={top[0]} second={top[1]} /> : null}
            <Form method="get" action="/search" className="fp-search" role="search">
              <label htmlFor="fp-q" className="sr">
                Player name or tag
              </label>
              <SuggestField id="fp-q" placeholder="Find a player by name or #tag" />
              <button className="btn" type="submit">
                Find
              </button>
            </Form>
          </div>
          <section
            className="fp-top"
            aria-labelledby="fp-top-h"
            onKeyDown={(e) => moveFocusWithArrows(e, ".fp-list a")}
          >
            <div className="fp-top-head">
              <h2 id="fp-top-h" className="t-heading">
                {/* Phones show places 3 to 5 under the race, so they don't call it a top 10. */}
                <span className="fp-wide">Top 10 now</span>
                <span className="fp-phone">Close behind</span>
              </h2>
              <Link to="/leaderboards/tracked?view=live&page=1" className="fp-all">
                <span className="fp-wide">All rankings</span>
                <span className="fp-phone">See the top 10</span>
              </Link>
            </div>
            {expired ? (
              <p role="status">Loading the new Season’s rankings…</p>
            ) : data.error && !board ? (
              <p>The live board could not be read. Try again soon.</p>
            ) : top.length === 0 && board?.seasonResetPending ? (
              <p role="status">
                {num(board.seasonResetPending)}{" "}
                {board.seasonResetPending === 1 ? "player is" : "players are"} waiting for
                their Season reset. They rank once their profile shows the new Season.
              </p>
            ) : top.length === 0 ? (
              <p>The board fills after the first battles of the Season.</p>
            ) : (
              <>
                <ol className="fp-list" start={race ? 3 : 1}>
                  {top.slice(race ? 2 : 0).map((e) => (
                    <li key={e.tag}>
                      <Link to={playerPath(e.tag)} prefetch="intent">
                        <span className="fp-rank t-num">{e.rank}</span>
                        <span className="ellipsis fp-name">{e.name}</span>
                        <Delta value={e.todayChange} empty="" />
                        <span className="t-num fp-tr">{num(e.trophies)}</span>
                      </Link>
                    </li>
                  ))}
                </ol>
              </>
            )}
          </section>
        </div>
      </Sky>

      <div className="wrap">
        {data.dashboardEnabled ? (
          <section className="fp-teaser" aria-labelledby="fp-teaser-h">
            <div className="fp-teaser-copy">
              <h2 id="fp-teaser-h" className="t-title">
                Your day, as it happens
              </h2>
              <p className="lede">
                Link your account and watch every attack and defense land, with your
                projected place at the next Reset.
              </p>
              {data.loginAvailable ? (
                <p className="gate-actions">
                  <Link className="btn btn-sky" to="/signup">
                    Create account
                  </Link>
                  <Link className="btn btn-quiet" to="/login">
                    Sign in
                  </Link>
                </p>
              ) : null}
            </div>
            <figure className="fp-sample" aria-label="Example of a Legend day">
              <p className="fp-sample-tag t-small">Example</p>
              <div className="fp-sample-net">
                <span className="t-num fp-sample-big">+154</span>
                <span className="t-label">Day 23 so far</span>
              </div>
              <div className="fp-sample-sides">
                <div>
                  <p className="t-label">
                    <span className="up">+208</span> from 6 attacks
                  </p>
                  <Slots slots={SAMPLE_ATTACKS} side="attack" size="lg" />
                </div>
                <div>
                  <p className="t-label">
                    <span className="down">−104</span> from 5 defenses
                  </p>
                  <Slots slots={SAMPLE_DEFENSES} side="defense" size="lg" />
                </div>
              </div>
              <div className="fp-sample-place">
                <p className="t-label">
                  Projected place at Reset <b className="t-num fp-proj">#1,140</b>
                </p>
                <RangeMeter
                  low={1105}
                  high={1190}
                  mid={1140}
                  domain={[1050, 1300]}
                  invert
                  label="Projected place 1,140, likely between 1,105 and 1,190"
                />
                <p className="fp-range t-small">
                  <span>#1,190</span>
                  <span>#1,105</span>
                </p>
              </div>
            </figure>
          </section>
        ) : null}

        {data.error && board ? <Notice>{data.error.error.message}</Notice> : null}
      </div>
    </main>
  );
}
