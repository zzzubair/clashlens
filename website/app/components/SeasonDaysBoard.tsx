import { Suspense, useState, type CSSProperties } from "react";
import { Await } from "react-router";

import type { SeasonData, SeasonDay } from "../lib/dashboard-cards";
import { utcDate } from "../lib/date-format";

const DAY_MS = 86_400_000;
const STEPS = 4;
const count = (value: number) => value.toLocaleString("en-US");
const signed = (value: number) =>
  value > 0 ? `+${count(value)}` : value < 0 ? `−${count(-value)}` : "0";
const fullRank = (rank: number | null) => (rank === null ? "–" : `#${count(rank)}`);
const shortRank = (rank: number | null) =>
  rank === null
    ? "–"
    : rank < 10_000
      ? `#${count(rank)}`
      : `#${(rank / 1000).toFixed(rank < 100_000 ? 1 : 0)}k`;

type Kind = "played" | "shield" | "missing" | "today" | "future";

export function SeasonDaysBoard({
  data,
  now,
}: {
  data: SeasonData;
  now: { trophies: number | null; rank: number | null };
}) {
  const [picked, setPicked] = useState<number | null>(null);
  if (data.today === null)
    return (
      <section className="da-story" aria-labelledby="da-story-title">
        <header className="da-story-head">
          <h2 id="da-story-title">Season story</h2>
        </header>
        <p className="da-story-read">This Season's days are not known yet.</p>
      </section>
    );
  const today = data.today;
  const byDay = new Map(data.days.map((day) => [day.day, day]));
  const widest = Math.max(1, ...data.days.map((day) => Math.abs(day.net ?? 0)));
  const date = (day: number) =>
    data.startMs === null
      ? null
      : utcDate(data.startMs + (day - 1) * DAY_MS, { weekday: true });
  const kindOf = (number: number): Kind => {
    if (number === today) return "today";
    if (number > today) return "future";
    const saved = byDay.get(number);
    if (!saved || saved.kind === "missing" || saved.endTrophies === null)
      return "missing";
    return saved.kind;
  };
  const moved = (day: SeasonDay) => {
    const before = byDay.get(day.day - 1)?.rank ?? null;
    return day.rank === null || before === null ? null : before - day.rank;
  };
  const say = (number: number): string => {
    const kind = kindOf(number);
    const when = [`Day ${number}`, date(number)].filter(Boolean).join(", ");
    if (kind === "today")
      return `${when}: today, ${now.trophies === null ? "–" : count(now.trophies)} trophies, rank ${fullRank(now.rank)} now`;
    if (kind === "future") return `${when}: still to come`;
    const day = byDay.get(number);
    if (!day || kind === "missing") return `${when}: no saved result`;
    const places = moved(day);
    const move =
      places === null || places === 0
        ? ""
        : ` (${places > 0 ? "up" : "down"} ${count(Math.abs(places))})`;
    const parts = [
      `ended on ${count(day.endTrophies ?? 0)} trophies at rank ${fullRank(day.rank)}${move}`,
      day.kind === "shield"
        ? "no battles"
        : day.net === null
          ? null
          : `net ${signed(day.net)}${
              day.offense !== null && day.defense !== null
                ? `, ${signed(day.offense)} on attack and ${signed(day.defense)} on defense`
                : ""
            }`,
    ].filter(Boolean);
    return `${when}: ${parts.join("; ")}`;
  };
  const shown = picked ?? (today > 1 ? today - 1 : today);
  return (
    <section className="da-story" aria-labelledby="da-story-title">
      <header className="da-story-head">
        <h2 id="da-story-title">Season story</h2>
        <p className="da-story-key" aria-hidden="true">
          <span>Lost</span>
          <i data-tone="down" />
          <i />
          <i data-tone="up" />
          <span>Gained</span>
        </p>
      </header>
      <ol
        className="da-days"
        aria-label="Trophies and rank at the end of each Legend day"
      >
        {Array.from({ length: data.dayCount }, (_, index) => {
          const number = index + 1;
          const kind = kindOf(number);
          const day = byDay.get(number);
          const net = kind === "played" ? (day?.net ?? 0) : 0;
          const style =
            kind === "played" && net !== 0
              ? ({
                  "--step": Math.max(1, Math.ceil((Math.abs(net) / widest) * STEPS)),
                } as CSSProperties)
              : undefined;
          const trophies =
            kind === "today" ? now.trophies : kind === "future" ? null : day?.endTrophies;
          const rank = kind === "today" ? now.rank : (day?.rank ?? null);
          const body = (
            <>
              <span className="da-day-n">{kind === "today" ? "Today" : number}</span>
              {kind === "future" ? null : (
                <>
                  <b>
                    {trophies === null || trophies === undefined ? "–" : count(trophies)}
                  </b>
                  <span className="da-day-rank">{shortRank(rank)}</span>
                </>
              )}
            </>
          );
          return (
            <li
              key={number}
              data-kind={kind}
              data-tone={net > 0 ? "up" : net < 0 ? "down" : undefined}
              style={style}
            >
              {kind === "future" ? (
                <span className="da-day" aria-label={say(number)}>
                  {body}
                </span>
              ) : (
                <button
                  type="button"
                  className="da-day"
                  aria-pressed={shown === number}
                  aria-label={say(number)}
                  onClick={() => setPicked(picked === number ? null : number)}
                >
                  {body}
                </button>
              )}
            </li>
          );
        })}
      </ol>
      <p className="da-story-read" aria-live="polite">
        {say(shown)}
      </p>
    </section>
  );
}

export function SeasonDaysRead({
  read,
  now,
}: {
  read: SeasonData | null | undefined | Promise<SeasonData | null>;
  now: { trophies: number | null; rank: number | null };
}) {
  if (!read) return null;
  if (!(read instanceof Promise)) return <SeasonDaysBoard data={read} now={now} />;
  return (
    <Suspense fallback={null}>
      <Await resolve={read} errorElement={null}>
        {(data: SeasonData | null) =>
          data ? <SeasonDaysBoard data={data} now={now} /> : null
        }
      </Await>
    </Suspense>
  );
}
