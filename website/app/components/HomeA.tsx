import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { Link, useRevalidator, useSearchParams } from "react-router";

import { shortAge } from "../lib/age-format";
import type { TrackedLeaderboard, TrackedPlayerEntry } from "../lib/contracts";
import { canonicalPlayerPath } from "../lib/player-tag";
import { useBackState } from "./BackLink";
import { ErrorNotice } from "./ErrorNotice";
import type { FrontPageData } from "./FrontPage";
import { ShieldIcon, SwordIcon } from "./GameIcons";
import { latestObservation } from "./LeaderboardShared";
import { PageSearch } from "./PageSearch";
import { formatTimestamp, OLD_UPDATE_SECONDS, useServerTime } from "./Provenance";
import { SavedLine } from "./SavedLine";
import { useSeasonReread } from "./SeasonReread";

const RANKINGS_PATH = "/leaderboards/tracked?view=live&page=1";
const LIVE_READ_MS = 30_000;
const MOVE_MS = 440;
const COUNT_MS = 640;
const count = (value: number) => value.toLocaleString("en-US");

export function HomeA({ data }: { data: FrontPageData }) {
  const [searchParams] = useSearchParams();
  const seasonExpired = useSeasonReread(
    data.leaderboard?.generatedAt,
    !!data.leaderboard?.seasonResetPending,
    true,
    false,
    data.leaderboard?.calendar?.season_end,
  );
  const leaderboard = seasonExpired ? null : data.leaderboard;
  return (
    <main id="main-content" tabIndex={-1} className="home-a look-a">
      {searchParams.get("logout") === "unrecorded" ? (
        <SavedLine failed>
          You are signed out on this browser, but Clash Lens could not record it.
        </SavedLine>
      ) : searchParams.get("saved") === "logout" ? (
        <SavedLine>You&apos;re signed out.</SavedLine>
      ) : null}
      <div className="lk-wrap ha-stage">
        <section className="ha-lead" aria-label="Clash Lens" data-land="horizon">
          <h1 data-plot="open" data-land-sun>
            <img
              className="ha-logo"
              src="/images/clashlens-wordmark.svg"
              alt="Clash Lens"
              width="660"
              height="404"
            />
          </h1>
          <p data-plot="open">The control room for your ranked push.</p>
          <PageSearch submitLabel="Find" />
        </section>
        <LiveTopTen leaderboard={leaderboard} seasonExpired={seasonExpired} />
        {data.error ? <ErrorNotice error={data.error} /> : null}
        {data.dashboardEnabled ? (
          <FinishTeaser loginAvailable={data.loginAvailable} />
        ) : null}
      </div>
    </main>
  );
}

function LiveTopTen({
  leaderboard,
  seasonExpired,
}: {
  leaderboard: TrackedLeaderboard | null;
  seasonExpired: boolean;
}) {
  const [paused, setPaused] = useState(false);
  const board = useRef<HTMLOListElement>(null);
  const revalidator = useRevalidator();
  const reading = useRef(revalidator.state);
  reading.current = revalidator.state;
  const revalidate = useRef(revalidator.revalidate);
  revalidate.current = revalidator.revalidate;

  useEffect(() => {
    if (paused) return;
    const timer = window.setInterval(() => {
      if (
        document.hidden ||
        reading.current !== "idle" ||
        board.current?.matches(":focus-within")
      )
        return;
      void revalidate.current();
    }, LIVE_READ_MS);
    return () => window.clearInterval(timer);
  }, [paused]);

  const entries = leaderboard?.entries ?? [];
  const now = useServerTime(leaderboard?.generatedAt);
  const observedAt = leaderboard
    ? (leaderboard.sourceObservations?.newestObservedAt ?? latestObservation(entries))
    : null;
  const ages = entries.map((entry) =>
    Math.max(0, Math.floor((now - Date.parse(entry.freshness.observedAt)) / 1000)),
  );
  const old = ages.filter((age) => age > OLD_UPDATE_SECONDS).length;
  const shownAt =
    old > 0 && old === entries.length ? latestObservation(entries) : observedAt;
  return (
    <section
      className="ha-live lk-sign lk-posts"
      aria-labelledby="ha-live-title"
      data-plot
    >
      <div className="ha-live-head">
        <h2 id="ha-live-title">
          <img src="/images/legend-league.webp" alt="" width="34" height="34" />
          Live top 10
          <small>Legend League</small>
        </h2>
        {entries.length > 0 ? (
          <button
            type="button"
            className="ha-pause"
            data-paused={paused || undefined}
            aria-label={`${paused ? "Resume" : "Pause"} live rankings`}
            onClick={() => setPaused((was) => !was)}
          >
            {paused ? "Resume" : "Pause"}
          </button>
        ) : null}
      </div>
      {seasonExpired ? (
        <p className="ha-empty" role="status">
          Loading the new Season&apos;s rankings…
        </p>
      ) : entries.length > 0 ? (
        <Leaders entries={entries} listRef={board} />
      ) : leaderboard?.seasonResetPending ? (
        <div className="ha-empty">
          <h3>Waiting for the new Season</h3>
          <p role="status">
            {count(leaderboard.seasonResetPending)} tracked{" "}
            {leaderboard.seasonResetPending === 1 ? "player is" : "players are"} waiting
            for their Season reset.
          </p>
        </div>
      ) : leaderboard ? (
        <div className="ha-empty">
          <h3>No standings yet</h3>
          <p>Check back after player updates have been saved.</p>
        </div>
      ) : (
        <div className="ha-empty">
          <h3>Rankings are unavailable</h3>
          <p>The saved leaderboard could not be loaded. Try again later.</p>
        </div>
      )}
      {leaderboard && leaderboard.totalEntries > 0 && shownAt ? (
        <p className="ha-live-foot">
          <Link to={RANKINGS_PATH}>
            All {count(leaderboard.totalEntries)} ranked players
          </Link>
          {old > 0 && old < entries.length ? (
            <span>
              {old} of {entries.length} more than 10 minutes old
            </span>
          ) : (
            <span>
              Updated{" "}
              <time dateTime={shownAt} title={formatTimestamp(shownAt)}>
                {shortAge(Math.max(0, Math.floor((now - Date.parse(shownAt)) / 1000)))}{" "}
                ago
              </time>
            </span>
          )}
        </p>
      ) : null}
    </section>
  );
}

function Leaders({
  entries,
  listRef,
}: {
  entries: TrackedPlayerEntry[];
  listRef: RefObject<HTMLOListElement | null>;
}) {
  const backState = useBackState("Clash Lens");
  const leader = entries.find((entry) => entry.rank === 1) ?? entries[0];
  const shown = useRef(new Map<string, { top: number; trophies: number }>());
  const [changed, setChanged] = useState<Map<string, number>>(new Map());

  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const moving = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const before = shown.current;
    const next = new Map<string, { top: number; trophies: number }>();
    const counts = new Map<string, number>();
    for (const row of list.querySelectorAll<HTMLElement>("[data-tag]")) {
      const tag = row.dataset.tag ?? "";
      const entry = entries.find((item) => item.tag === tag);
      if (!entry) continue;
      next.set(tag, { top: row.offsetTop, trophies: entry.trophies });
      const was = before.get(tag);
      if (!was) continue;
      if (was.trophies !== entry.trophies) counts.set(tag, was.trophies);
      const shift = was.top - row.offsetTop;
      if (moving && shift)
        row.animate([{ transform: `translateY(${shift}px)` }, { transform: "none" }], {
          duration: MOVE_MS,
          easing: "cubic-bezier(.22,.8,.28,1)",
        });
    }
    shown.current = next;
    if (counts.size) setChanged(counts);
  }, [entries, listRef]);

  return (
    <ol className="ha-board" ref={listRef} aria-label="Top 10 by trophies">
      <li className="ha-guide" aria-hidden="true">
        <span>Rank</span>
        <span>Player</span>
        <span className="ha-clan">Clan</span>
        <span>Move</span>
        <span>To first</span>
        <span>Trophies</span>
      </li>
      {entries.map((entry) => {
        const clan = entry.clan && entry.clan !== "Unknown" ? entry.clan : null;
        const move = entry.resetRank === null ? null : entry.resetRank - entry.rank;
        const gap = leader ? leader.trophies - entry.trophies : 0;
        const label = [
          `${entry.name}`,
          clan,
          `rank ${entry.rank}`,
          move === null
            ? null
            : move === 0
              ? "unchanged since Reset"
              : `${move > 0 ? "up" : "down"} ${Math.abs(move)} since Reset`,
          `${count(entry.trophies)} trophies`,
          gap > 0 ? `${count(gap)} behind first` : null,
        ]
          .filter(Boolean)
          .join(", ");
        return (
          <li
            key={entry.tag}
            data-tag={entry.tag}
            data-place={entry.rank <= 3 ? entry.rank : undefined}
          >
            <Link
              className="ha-row"
              to={canonicalPlayerPath(entry.tag)}
              state={backState}
              aria-label={label}
              title={clan ? `${entry.name} / ${clan}` : entry.name}
            >
              <span className="ha-plate">{entry.rank}</span>
              <bdi className="ha-player">{entry.name}</bdi>
              {clan ? (
                <bdi className="ha-clan">{clan}</bdi>
              ) : (
                <span className="ha-clan ha-no-clan">No clan</span>
              )}
              <Movement move={move} />
              <span className="ha-gap">{gap > 0 ? `−${count(gap)}` : "0"}</span>
              <b className="ha-trophies">
                <CountUp
                  value={entry.trophies}
                  from={changed.get(entry.tag)}
                  onDone={() =>
                    setChanged((was) => {
                      if (!was.has(entry.tag)) return was;
                      const next = new Map(was);
                      next.delete(entry.tag);
                      return next;
                    })
                  }
                />
              </b>
            </Link>
          </li>
        );
      })}
    </ol>
  );
}

function Movement({ move }: { move: number | null }) {
  if (move === null || move === 0)
    return (
      <span className="ha-move" data-tone="flat" aria-hidden="true">
        –
      </span>
    );
  return (
    <span className="ha-move" data-tone={move > 0 ? "up" : "down"} aria-hidden="true">
      <svg viewBox="0 0 10 12" fill="currentColor" aria-hidden="true">
        <path
          d="M4 0h2v2h2v2h2v2H7v6H3V6H0V4h2V2h2z"
          transform={move < 0 ? "rotate(180 5 6)" : undefined}
        />
      </svg>
      {Math.abs(move)}
    </span>
  );
}

function CountUp({
  value,
  from,
  onDone,
}: {
  value: number;
  from: number | undefined;
  onDone: () => void;
}) {
  const [shown, setShown] = useState<number | null>(null);
  const done = useRef(onDone);
  done.current = onDone;
  useLayoutEffect(() => {
    if (
      from === undefined ||
      from === value ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      setShown(null);
      if (from !== undefined) done.current();
      return;
    }
    setShown(from);
    const start = performance.now();
    let frame = requestAnimationFrame(function tick(time) {
      const part = Math.min(1, Math.max(0, time - start) / COUNT_MS);
      if (part < 1) {
        setShown(Math.round(value + (from - value) * (1 - part) ** 2));
        frame = requestAnimationFrame(tick);
      } else {
        setShown(null);
        done.current();
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [value, from]);
  const tone =
    shown === null || from === undefined ? undefined : value > from ? "up" : "down";
  return <span data-tone={tone}>{count(shown ?? value)}</span>;
}

const SAMPLE_ATTACKS = [40, 40, 32, 40, 40, 16];
const SAMPLE_DEFENSES = [-16, -32, 0, -40, -16];

function FinishTeaser({ loginAvailable }: { loginAvailable: boolean }) {
  return (
    <section
      className="ha-join lk-sign lk-posts"
      aria-labelledby="ha-join-title"
      data-plot
    >
      <div className="ha-invite">
        <h2 id="ha-join-title">Where will you finish?</h2>
        <p>
          Your dashboard projects your rank at Reset. Get Discord alerts when your base is
          hit.
        </p>
      </div>
      <figure className="ha-example">
        <figcaption>
          <strong>Sample dashboard</strong>
          Legend day 16
        </figcaption>
        <div className="ha-sample-ranks">
          <span>
            Last Reset<b>#1,288</b>
          </span>
          <span>
            Now<b>#1,188</b>
          </span>
          <span>
            Projected place<b>#1,140</b>
          </span>
        </div>
        <SampleHits label="Attacks" scores={SAMPLE_ATTACKS} tone="up" />
        <SampleHits label="Defenses" scores={SAMPLE_DEFENSES} tone="down" />
      </figure>
      {loginAvailable ? (
        <Link className="lk-primary ha-primary" to="/signup?returnPath=%2F">
          Create a free account
        </Link>
      ) : (
        <p className="ha-note" role="status">
          Sign-in is not available right now.
        </p>
      )}
    </section>
  );
}

function SampleHits({
  label,
  scores,
  tone,
}: {
  label: string;
  scores: number[];
  tone: "up" | "down";
}) {
  const total = scores.reduce((sum, score) => sum + score, 0);
  const signed = (n: number) => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "0");
  return (
    <>
      <p className="ha-hit-head">
        {tone === "up" ? <SwordIcon /> : <ShieldIcon />}
        <strong>{label}</strong>
        {scores.length}/8
        <b data-tone={tone}>{signed(total)}</b>
      </p>
      <div className="ha-hits" data-tone={tone} aria-hidden="true">
        {Array.from({ length: 8 }, (_, index) => {
          const score = scores[index];
          return (
            <span key={index} data-held={score === 0 || undefined}>
              {score === undefined ? "" : signed(score)}
            </span>
          );
        })}
      </div>
    </>
  );
}
