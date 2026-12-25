import { Fragment, useEffect, useRef, type ReactNode } from "react";

import type { CardId } from "../lib/dashboard";
import type { ClockData } from "../lib/dashboard-cards";
import type { DashboardPreview } from "../lib/dashboard-data";
import { LegendClock } from "./LegendClock";
import type { BasesDay } from "./OpponentsCard";

const TODAY_CARDS: readonly CardId[] = ["legend-day", "legend-clock"];
const NEAR_CARDS: readonly CardId[] = ["rivals-watch", "goal"];
const FIRST: readonly CardId[] = [...TODAY_CARDS, ...NEAR_CARDS, "bases", "heat-map"];

export function TodayLayout({
  cards,
  custom,
  body,
  grid,
  story,
}: {
  cards: CardId[];
  custom: boolean;
  body: (card: CardId) => ReactNode;
  grid: (cards: CardId[]) => ReactNode;
  story: ReactNode;
}) {
  const order = custom
    ? cards
    : [
        ...FIRST.filter((card) => cards.includes(card)),
        ...cards.filter((card) => !FIRST.includes(card)),
      ];
  const part = (card: CardId) => (
    <div key={card} className="dt-part" data-card={card}>
      {body(card)}
    </div>
  );
  const sign = (label: "Today" | "Near you", members: readonly CardId[]) => {
    const shown = members.filter((card) => cards.includes(card));
    return (
      <section
        key={label}
        className={`dt-sign ${label === "Today" ? "dt-today" : "dt-near"}`}
        aria-label={label}
        data-parts={shown.length}
        data-plot
      >
        {shown.map(part)}
      </section>
    );
  };
  const blocks: ReactNode[] = [];
  const placed = new Set<string>();
  let run: CardId[] = [];
  const flush = () => {
    if (run.length) blocks.push(<Fragment key={run.join(" ")}>{grid(run)}</Fragment>);
    run = [];
  };
  for (const card of order) {
    const block = TODAY_CARDS.includes(card)
      ? "Today"
      : NEAR_CARDS.includes(card)
        ? "Near you"
        : card === "heat-map"
          ? "story"
          : null;
    if (block === null) {
      run.push(card);
      continue;
    }
    if (placed.has(block)) continue;
    placed.add(block);
    flush();
    blocks.push(
      block === "story" ? (
        <Fragment key="story">{story}</Fragment>
      ) : (
        sign(block, block === "Today" ? TODAY_CARDS : NEAR_CARDS)
      ),
    );
  }
  flush();
  return <div className="dt-layout">{blocks}</div>;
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
    label: "Layout",
    options: [
      ["current", "Current"],
      ["today", "New"],
    ],
  },
  {
    cookie: "cl-day",
    key: "day",
    label: "Day",
    options: [
      ["live", "Live"],
      ["sample", "Full day"],
    ],
  },
] as const;

export function DashboardPicker({ preview }: { preview: DashboardPreview }) {
  return (
    <section
      className="dash-picker lk-sign"
      aria-labelledby="dash-picker-title"
      data-plot
    >
      <h2 id="dash-picker-title">Preview</h2>
      {SWITCHES.map((group) => (
        <div
          key={group.key}
          className="dash-picker-group"
          role="group"
          aria-labelledby={`dash-picker-${group.key}`}
        >
          <span id={`dash-picker-${group.key}`} className="dash-picker-label">
            {group.label}
          </span>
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
        </div>
      ))}
    </section>
  );
}
