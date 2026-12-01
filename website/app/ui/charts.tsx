import { useId, useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { num, signed } from "./parts";
import { PixelStar } from "./pixel";

/* Chart grammar used everywhere:
   - green is trophies won (attacks), red is trophies lost (defenses),
     gold is the trophy total, the theme's ink is the net result;
   - solid marks are proven numbers, dithered marks are estimates or
     results still coming in. */

export type DayBar = {
  key: string;
  value: number | null;
  label: string;
  partial?: boolean;
};

/** Small signed bars, one per Legend day, on a shared zero line. */
export function DayBars({
  days,
  scale,
  height = 28,
  className = "",
}: {
  days: DayBar[];
  scale?: number;
  height?: number;
  className?: string;
}) {
  const max = scale ?? Math.max(1, ...days.map((d) => Math.abs(d.value ?? 0)));
  const total = days.reduce((sum, d) => sum + (d.value ?? 0), 0);
  const known = days.filter((d) => d.value !== null).length;
  return (
    <span
      className={`daybars ${className}`}
      style={{ "--h": `${height}px` } as CSSProperties}
      role="img"
      aria-label={
        known === 0
          ? "No finished days"
          : `${known} day${known === 1 ? "" : "s"}: ${days.map((d) => `${d.label} ${signed(d.value, "no result")}`).join(", ")}; total ${signed(total)}`
      }
    >
      {days.map((d) => {
        if (d.value === null) return <i key={d.key} className="db-none" />;
        const h = Math.max(2, Math.round((Math.abs(d.value) / max) * (height / 2)));
        return (
          <i
            key={d.key}
            className={`${d.value >= 0 ? "db-up" : "db-down"}${d.partial ? " dither" : ""}`}
            style={{ "--v": `${h}px` } as CSSProperties}
          />
        );
      })}
    </span>
  );
}

export type Slot = { trophies: number; stars: number; label?: string } | null;

/** Eight attack or defense slots: filled squares for battles, their
 *  colour strength by trophies, empty outlines for battles not yet fought. */
export function Slots({
  slots,
  side,
  size = "sm",
  pending = 0,
}: {
  slots: Slot[];
  side: "attack" | "defense";
  size?: "sm" | "lg";
  pending?: number;
}) {
  const filled = slots.filter(Boolean).length;
  const cells: ReactNode[] = [];
  for (let i = 0; i < 8; i++) {
    const s = slots[i];
    if (s) {
      cells.push(
        <li key={i} className={`slot ${side}`} title={s.label}>
          {size === "lg" ? (
            <>
              <span className="slot-n">{signed(s.trophies)}</span>
              <span className="slot-s" aria-hidden="true">
                {[0, 1, 2].map((k) => (
                  <PixelStar key={k} on={k < s.stars} />
                ))}
              </span>
            </>
          ) : null}
        </li>,
      );
    } else {
      cells.push(
        <li key={i} className={`slot free${i < filled + pending ? " soon" : ""}`} />,
      );
    }
  }
  return (
    <ol
      className={`slots ${size} ${side}`}
      aria-label={`${filled} of 8 ${side === "attack" ? "attacks" : "defenses"}${
        filled
          ? `: ${slots
              .filter(Boolean)
              .map((s) => `${signed(s!.trophies)} (${s!.stars} stars)`)
              .join(", ")}`
          : ""
      }`}
    >
      {cells}
    </ol>
  );
}

/** A day's eight battles on one side as small tiles in time order, each the
 *  medal of its stars (gold 3, silver 2, bronze 1, ruby 0); battles not
 *  fought are the track. Down a column of days they show a Season's form. */
export function StarTiles({
  events,
  side,
}: {
  events: Array<{ stars: number; battleTimestamp: string }>;
  side: "attack" | "defense";
}) {
  const sorted = [...events]
    .sort((a, b) => Date.parse(a.battleTimestamp) - Date.parse(b.battleTimestamp))
    .slice(0, 8);
  const three = sorted.filter((e) => e.stars === 3).length;
  return (
    <span
      className={`star-tiles ${side}`}
      role="img"
      aria-label={
        sorted.length
          ? `${sorted.length} ${side === "attack" ? "attacks" : "defenses"}, ${three} with 3 stars${side === "defense" ? " against" : ""}`
          : `No ${side === "attack" ? "attacks" : "defenses"}`
      }
    >
      {Array.from({ length: 8 }, (_, i) => {
        const e = sorted[i];
        return (
          <i key={i} className={e ? `m${Math.max(0, Math.min(3, e.stars))}` : "free"} />
        );
      })}
    </span>
  );
}

const hh = (h: number) => `${String(h % 24).padStart(2, "0")}:00`;

/** When a player's battles land across the Legend day, Reset to Reset:
 *  attacks rise above the line, defenses hang below, one column an hour.
 *  The sentence above names the busiest three hours of attacks. */
export function BattleClock({
  attacks,
  defenses,
}: {
  attacks: string[];
  defenses: string[];
}) {
  // Hours counted from the 05:00 UTC Reset, so a column is a place in the day.
  const bucket = (times: string[]) => {
    const out = Array<number>(24).fill(0);
    for (const t of times) {
      const ms = Date.parse(t);
      if (Number.isFinite(ms)) out[(new Date(ms).getUTCHours() + 19) % 24] += 1;
    }
    return out;
  };
  const up = bucket(attacks);
  const down = bucket(defenses);
  const max = Math.max(1, ...up, ...down);
  const total = attacks.length;
  let peak = 0;
  for (let i = 1; i < 24; i++) {
    const at = (k: number) => up[k % 24] + up[(k + 1) % 24] + up[(k + 2) % 24];
    if (at(i) > at(peak)) peak = i;
  }
  const inPeak = up[peak] + up[(peak + 1) % 24] + up[(peak + 2) % 24];
  return (
    <figure className="bclock">
      {total ? (
        <figcaption className="bclock-say">
          <b>
            {Math.round((inPeak / total) * 100)}% of attacks land {hh(peak + 5)}–
            {hh(peak + 8)} UTC
          </b>
          , from {total} attacks.
        </figcaption>
      ) : null}
      <div
        className="bclock-plot"
        role="img"
        aria-label={`Battles by hour from the 05:00 UTC Reset: attacks ${up.join(", ")}; defenses ${down.join(", ")}`}
      >
        {up.map((a, i) => (
          <span
            key={i}
            className={`bclock-col${i >= peak && i < peak + 3 ? " peak" : ""}`}
          >
            <i className="bc-up" style={{ height: `${(a / max) * 100}%` }} />
            <i className="bc-down" style={{ height: `${(down[i] / max) * 100}%` }} />
          </span>
        ))}
      </div>
      <div className="bclock-axis t-small" aria-hidden="true">
        <span>05:00</span>
        <span>11:00</span>
        <span>17:00</span>
        <span>23:00</span>
        <span>05:00</span>
      </div>
      <p className="bclock-key t-small" aria-hidden="true">
        <span>
          <i className="bc-up" /> attacks
        </span>
        <span>
          <i className="bc-down" /> defenses
        </span>
      </p>
    </figure>
  );
}

/** Where one number sits in a low–high range, with an optional middle mark. */
export function RangeMeter({
  low,
  high,
  mid,
  domain,
  invert = false,
  label,
}: {
  low: number;
  high: number;
  mid?: number | null;
  domain: [number, number];
  invert?: boolean;
  label: string;
}) {
  const [d0, d1] = domain;
  const pos = (v: number) => {
    const t = (v - d0) / Math.max(1, d1 - d0);
    return `${(invert ? 1 - t : t) * 100}%`;
  };
  const a = invert ? high : low;
  const b = invert ? low : high;
  // The likely range, dithered (an estimate), densest in its middle half.
  const q1 = a + (b - a) * 0.25;
  const q3 = a + (b - a) * 0.75;
  const span = (from: number, to: number, cls: string) => (
    <i
      className={`range-span ${cls}`}
      style={{ left: pos(from), width: `calc(${pos(to)} - ${pos(from)})` }}
    />
  );
  return (
    <div className="range" role="img" aria-label={label}>
      <i className="range-track" />
      {span(a, b, "dz-1")}
      {span(q1, q3, "dz-2")}
      {mid !== null && mid !== undefined ? (
        <i className="range-mid" style={{ left: pos(mid) }} />
      ) : null}
      {/* The range's two places, under its own ends rather than the track's. */}
      <span className="range-end t-small" style={{ left: pos(a) }}>
        #{num(a)}
      </span>
      <span className="range-end r t-small" style={{ left: pos(b) }}>
        #{num(b)}
      </span>
    </div>
  );
}

export type PathPoint = {
  key: string;
  label: string;
  /** Trophies at the Reset that ended this day (or now, for today). */
  end: number | null;
  gain: number | null;
  loss: number | null;
  net: number | null;
  rank?: number | null;
  live?: boolean;
  /** This day opens a new Season (the line starts again). */
  seasonStart?: boolean;
  note?: string;
};

/** The trophy path across Legend days. Hover or focus a column for that
 *  day's total, gain and loss. */
export function PathChart({
  points,
  height = 220,
  compareLabel,
}: {
  points: PathPoint[];
  height?: number;
  compareLabel?: string;
}) {
  const uid = useId();
  const [hover, setHover] = useState<number | null>(null);
  const n = points.length;
  const ends = points.map((p) => p.end).filter((v): v is number => v !== null);
  const lo = ends.length ? Math.min(...ends) : 0;
  const hi = ends.length ? Math.max(...ends) : 1;
  const pad = Math.max(20, (hi - lo) * 0.12);
  const y0 = Math.floor((lo - pad) / 50) * 50;
  const y1 = Math.ceil((hi + pad) / 50) * 50;
  const xPct = (i: number) => ((i + 0.5) / n) * 100;
  const yPct = (v: number) => (1 - (v - y0) / Math.max(1, y1 - y0)) * 100;

  // One stepped run per Season, so the line breaks at a Season start. Each
  // day is a flat step across its own column: a total held from one Reset
  // to the next, drawn the way the game counts it.
  const runs = useMemo(() => {
    const out: Array<Array<[number, number, number]>> = [];
    let run: Array<[number, number, number]> = [];
    points.forEach((p, i) => {
      if ((p.seasonStart || p.end === null) && run.length) {
        out.push(run);
        run = [];
      }
      if (p.end !== null) run.push([(i / n) * 100, ((i + 1) / n) * 100, yPct(p.end)]);
    });
    if (run.length) out.push(run);
    return out;
  }, [points, y0, y1]);
  const stepPath = (run: Array<[number, number, number]>) =>
    run.map(([a, b, y], k) => `${k ? "L" : "M"}${a},${y}L${b},${y}`).join("");

  const ticks: number[] = [];
  const stepRaw = (y1 - y0) / 4;
  const step = stepRaw > 200 ? 250 : stepRaw > 100 ? 100 : 50;
  for (let v = Math.ceil(y0 / step) * step; v <= y1; v += step) ticks.push(v);
  const active = hover !== null ? points[hover] : null;

  return (
    <figure className="path" aria-labelledby={`${uid}-cap`}>
      <figcaption id={`${uid}-cap`} className="sr">
        {compareLabel ?? "Trophies at each Reset"}
      </figcaption>
      <div className="path-plot" style={{ height }} onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => (
          <div key={t} className="path-tick" style={{ top: `${yPct(t)}%` }}>
            <span className="t-small">{num(t)}</span>
          </div>
        ))}
        {points.map((p, i) =>
          p.seasonStart && i > 0 ? (
            <div
              key={`s-${p.key}`}
              className={`path-season${i / n > 0.7 ? " flip" : ""}`}
              style={{ left: `${(i / n) * 100}%` }}
            >
              <span className="t-small">New Season, from 5,000</span>
            </div>
          ) : null,
        )}
        <svg
          className="path-svg"
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          {runs.map((run, r) => (
            <g key={r}>
              <path
                className="path-fill"
                d={`${stepPath(run)}L${run[run.length - 1][1]},100L${run[0][0]},100Z`}
              />
              <path className="path-line" d={stepPath(run)} />
            </g>
          ))}
        </svg>
        {points.map((p, i) =>
          p.end === null ? null : (
            <span
              key={p.key}
              className={`path-dot${p.live ? " live" : ""}${hover === i ? " on" : ""}`}
              style={{ left: `${xPct(i)}%`, top: `${yPct(p.end)}%` }}
            />
          ),
        )}
        <div className="path-cols" role="list" aria-label="Legend days">
          {points.map((p, i) => (
            <button
              key={p.key}
              type="button"
              role="listitem"
              className={`path-col${hover === i ? " on" : ""}`}
              onMouseEnter={() => setHover(i)}
              onFocus={() => setHover(i)}
              onBlur={() => setHover(null)}
              onClick={() => setHover(hover === i ? null : i)}
              aria-label={`${p.label}: ${p.end === null ? "no total" : `${num(p.end)} trophies`}, ${signed(p.net, "no result")}${
                p.rank ? `, rank ${num(p.rank)}` : ""
              }`}
            />
          ))}
        </div>
        {active ? (
          <div
            className={`path-read${hover! > n / 2 ? " flip" : ""}`}
            style={{ left: `${xPct(hover!)}%` }}
            aria-live="polite"
          >
            <b>{active.label}</b>
            <span className="t-num">{num(active.end)}</span>
            <span>
              <span className="up">{signed(active.gain)}</span>{" "}
              <span className="down">{signed(active.loss)}</span>
            </span>
            {active.rank ? (
              <span className="muted">#{num(active.rank)} at Reset</span>
            ) : null}
            {active.note ? <span className="muted">{active.note}</span> : null}
          </div>
        ) : null}
      </div>
      <div className="path-axis" aria-hidden="true">
        {points.map((p, i) => (
          <span key={p.key} className="t-small">
            {i === 0 || i === n - 1 || ((p.seasonStart || i % 7 === 0) && n - 1 - i >= 8)
              ? p.label
              : ""}
          </span>
        ))}
      </div>
    </figure>
  );
}

/** Every player on a board as a tick on one trophy axis: where the crowd
 *  is tight and where the gaps are. */
export function Crowd({
  items,
  highlight,
  label,
}: {
  items: Array<{ key: string; value: number; name: string; tone?: "up" | "down" | null }>;
  highlight?: string | null;
  label: string;
}) {
  if (items.length < 2) return null;
  const vals = items.map((i) => i.value);
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  const x = (v: number) => ((v - lo) / Math.max(1, hi - lo)) * 100;
  return (
    <div className="crowd" role="img" aria-label={label}>
      <div className="crowd-line" />
      {items.map((it) => (
        <i
          key={it.key}
          className={`crowd-tick ${it.tone ?? ""}${highlight === it.key ? " hi" : ""}`}
          style={{ left: `${x(it.value)}%` }}
          title={`${it.name} ${num(it.value)}`}
        />
      ))}
      <span className="crowd-end lo t-small">{num(lo)}</span>
      <span className="crowd-end hi t-small">{num(hi)}</span>
    </div>
  );
}

/** A horizontal bar for a share or rate, solid for the value and an
 *  optional baseline tick to compare with. */
export function Meter({
  value,
  max = 1,
  base,
  tone = "ink",
  label,
}: {
  value: number;
  max?: number;
  base?: number | null;
  tone?: string;
  label?: string;
}) {
  return (
    <span className={`meter ${tone}`} role={label ? "img" : undefined} aria-label={label}>
      <i style={{ width: `${Math.max(0, Math.min(1, value / max)) * 100}%` }} />
      {base !== null && base !== undefined ? (
        <b style={{ left: `${Math.max(0, Math.min(1, base / max)) * 100}%` }} />
      ) : null}
    </span>
  );
}
