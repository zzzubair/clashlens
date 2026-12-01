import { Form, Link, useSearchParams } from "react-router";
import type { TrackedLeaderboard, WebsiteErrorResponse } from "../lib/contracts";
import { Sky } from "../ui/sky";
import { RangeMeter, Slots, type Slot } from "../ui/charts";
import { Delta, Notice, ago, num, playerPath, useNow } from "../ui/parts";
import { Podium, RungList } from "../ui/pixel";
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

/** The top three on the podium: trophies, and how far behind first each is. */
function podiumPlaces(top: Entry[]) {
  return top.slice(0, 3).map((e, i) => {
    const gap = i === 0 ? e.trophies - top[1].trophies : top[0].trophies - e.trophies;
    const note =
      i === 0 ? (gap ? `leads by ${num(gap)}` : "level") : gap ? `${num(gap)} behind` : "level";
    return {
      key: e.tag,
      to: playerPath(e.tag),
      title: e.name,
      value: num(e.trophies),
      note,
      label: `${i + 1}. ${e.name}, ${num(e.trophies)} trophies, ${note}`,
    };
  });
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
  const podium = race && top.length >= 3;
  const rest = top.slice(podium ? 3 : 0);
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
            <Form method="get" action="/search" className="fp-search" role="search">
              <label htmlFor="fp-q" className="sr">
                Player name or tag
              </label>
              <SuggestField id="fp-q" placeholder="Find a player by name or #tag" />
              <button className="btn btn-gold" type="submit">
                Find
              </button>
            </Form>
          </div>
          {podium ? (
            <Podium places={podiumPlaces(top)} label="Top 3 now" />
          ) : null}
        </div>
      </Sky>

      <div className="wrap fp-ground">
        <section
          className="fp-top"
          aria-labelledby="fp-top-h"
        >
          <div className="fp-top-head">
            <h2 id="fp-top-h" className="t-title">
              {podium ? "Close behind" : "Top 10 now"}
            </h2>
            <Link to="/leaderboards/tracked?view=live&page=1" className="fp-all">
              All rankings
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
            <RungList
              start={podium ? 4 : 1}
              top={top[0].trophies}
              onKeyDown={(e) => moveFocusWithArrows(e, ".rungs a")}
              rungs={rest.map((e) => ({
                key: e.tag,
                to: playerPath(e.tag),
                rank: e.rank,
                name: e.name,
                trophies: e.trophies,
                start: e.todayChange == null ? null : e.trophies - e.todayChange,
                change: <Delta value={e.todayChange} empty="" />,
              }))}
            />
          )}
        </section>

        {data.dashboardEnabled ? (
          <section className="fp-teaser" aria-labelledby="fp-teaser-h">
            <div className="fp-teaser-copy">
              <h2 id="fp-teaser-h" className="t-title">
                Your day, as it happens
              </h2>
              <p className="lede">
                Every attack and defense as it lands, and your projected place at the next
                Reset.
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
              <div className="fp-sample-net">
                <span className="t-num fp-sample-big">+154</span>
                <span className="t-label">Day 23 so far · example</span>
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
