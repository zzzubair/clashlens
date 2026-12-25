import { useEffect, useRef, type ReactNode } from "react";

import type { CardId } from "../lib/dashboard";
import type { ClockData } from "../lib/dashboard-cards";
import type { DashboardPreview } from "../lib/dashboard-data";
import { LegendClock } from "./LegendClock";
import type { BasesDay } from "./OpponentsCard";

const TODAY_CARDS: readonly CardId[] = ["legend-day", "legend-clock"];
const NEAR_CARDS: readonly CardId[] = ["rivals-watch", "goal"];

export function TodayLayout({
  cards,
  body,
  grid,
  story,
}: {
  cards: CardId[];
  body: (card: CardId) => ReactNode;
  grid: (cards: CardId[]) => ReactNode;
  story: ReactNode;
}) {
  const today = TODAY_CARDS.filter((card) => cards.includes(card));
  const near = NEAR_CARDS.filter((card) => cards.includes(card));
  const rest = cards.filter((card) => !today.includes(card) && !near.includes(card));
  const part = (card: CardId) => (
    <div key={card} className="dt-part" data-card={card}>
      {body(card)}
    </div>
  );
  return (
    <div className="dt-layout">
      {today.length ? (
        <section
          className="dt-sign dt-today"
          aria-label="Today"
          data-parts={today.length}
          data-plot
        >
          {today.map(part)}
        </section>
      ) : null}
      {near.length ? (
        <section
          className="dt-sign dt-near"
          aria-label="Near you"
          data-parts={near.length}
          data-plot
        >
          {near.map(part)}
        </section>
      ) : null}
      {rest.includes("bases") ? grid(["bases"]) : null}
      {story}
      {grid(rest.filter((card) => card !== "bases"))}
    </div>
  );
}

export function TodayClock({
  data,
  nowMs,
  timeZone,
}: {
  data: ClockData;
  nowMs: number | null;
  timeZone: string;
}) {
  return (
    <LegendClock
      dayStartMs={data.dayStartMs}
      dayEndMs={data.dayEndMs}
      battles={data.battles}
      nowMs={data.sample?.asOfMs ?? nowMs}
      timeZone={timeZone}
    />
  );
}

export function FollowSample({ days, day }: { days: BasesDay; day: number }) {
  const followed = useRef<number | null>(null);
  useEffect(() => {
    if (followed.current === day) return;
    followed.current = day;
    days.choose(day);
  }, [days, day]);
  return null;
}

const SWITCHES = [
  {
    cookie: "cl-dash",
    key: "layout",
    label: "Dashboard layout",
    options: [
      ["current", "Current"],
      ["today", "New"],
    ],
  },
  {
    cookie: "cl-day",
    key: "day",
    label: "Day shown",
    options: [
      ["live", "Live"],
      ["sample", "Full day"],
    ],
  },
] as const;

export function DashboardPicker({ preview }: { preview: DashboardPreview }) {
  return (
    <div className="take-picker dash-picker" role="group" aria-label="Preview">
      {SWITCHES.map((group) => (
        <span
          key={group.key}
          className="dash-picker-group"
          role="group"
          aria-label={group.label}
        >
          {group.options.map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={preview[group.key] === value}
              onClick={() => {
                document.cookie = `${group.cookie}=${value}; path=/; max-age=2592000; samesite=lax`;
                window.location.reload();
              }}
            >
              {label}
            </button>
          ))}
        </span>
      ))}
    </div>
  );
}
