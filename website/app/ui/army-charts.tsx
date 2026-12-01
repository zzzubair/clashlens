import { useEffect, useRef, type CSSProperties } from "react";
import { starCount, starRate, type ArmyRow } from "../lib/army-stats";
import { unitArt } from "./army-art";
import { Icon } from "./icons";
import { num } from "./parts";
import "./army-charts.css";

/* The Analytics chart language: each army is its own art, and an attack's
   end is a medal (gold 3 stars, silver 2, bronze 1). */

const pct = (v: number) => `${(v * 100).toFixed(1)}%`;

/** How a row's attacks ended, 3 stars first: [3, 2, 1, 0] as shares. */
export function starShares(row: ArmyRow): [number, number, number, number] {
  if (!row.usageCount) return [0, 0, 0, 0];
  const three = starCount(row, 3);
  const two = starCount(row, 2);
  const one = starCount(row, 1);
  const zero = Math.max(0, row.usageCount - three - two - one);
  return [three, two, one, zero].map((c) => c / row.usageCount) as [
    number,
    number,
    number,
    number,
  ];
}

/** A row's attacks as a medal strip: gold for 3 stars, silver 2, bronze 1,
 *  empty for none; the tick is the average 3-star rate of every attack. */
export function MedalStrip({ row, avg }: { row: ArmyRow; avg?: number | null }) {
  const [three, two, one] = starShares(row);
  return (
    <span className="medals" aria-hidden="true">
      <i className="m3" style={{ width: `${three * 100}%` }} />
      <i className="m2" style={{ width: `${two * 100}%` }} />
      <i className="m1" style={{ width: `${one * 100}%` }} />
      {avg != null ? <b className="m-avg" style={{ left: `${avg * 100}%` }} /> : null}
    </span>
  );
}

/** A usage bar split by how its attacks ended: its length is the army's share of
 *  attacks (of `scale`), its gold, silver and bronze the 3, 2 and 1-star shares. */
export function MedalBar({ row, scale }: { row: ArmyRow; scale: number }) {
  const [three, two, one, zero] = starShares(row);
  return (
    <span className="medal-bar" aria-hidden="true">
      <span style={{ width: `${Math.min(1, row.usageRate / scale) * 100}%` }}>
        <i className="m3" style={{ flexGrow: three }} />
        <i className="m2" style={{ flexGrow: two }} />
        <i className="m1" style={{ flexGrow: one }} />
        <i className="m0" style={{ flexGrow: zero }} />
      </span>
    </span>
  );
}

/** The key under a medal strip: what each colour means. */
export function MedalKey({ few = false, note }: { few?: boolean; note?: string }) {
  return (
    <span className="medal-key t-small">
      <span>
        <i className="m3" /> 3 stars
      </span>
      <span>
        <i className="m2" /> 2
      </span>
      <span>
        <i className="m1" /> 1
      </span>
      <span>
        <i className="m0" /> 0
      </span>
      {note ? <span>{note}</span> : null}
      {few ? (
        <span className="mk-few">Grey: under 0.5% of attacks, too few to rate</span>
      ) : null}
    </span>
  );
}

/** An army's face: its first troop on a plate. */
export function Face({ unitKey, size = 40 }: { unitKey: string; size?: number }) {
  const src = unitArt(unitKey)[0];
  return src ? (
    <img className="face" src={src} alt="" width={size} height={size} decoding="async" />
  ) : (
    <span className="face" style={{ width: size, height: size }} />
  );
}

/** "1 in 4": how often an army is picked, in words a Clasher says. */
const oneIn = (v: number) => `1 in ${Math.max(1, Math.round(1 / v))}`;

/** The Armies page's answer in a sentence: the most used army, and the best 3-star one. */
export function LadderAnswer({ rows: all }: { rows: ArmyRow[] }) {
  const rows = all.filter((r) => r.usageRate >= 0.005);
  if (rows.length < 3) return null;
  const of100 = (row: ArmyRow) => Math.round(starRate(row, 3) * 100);
  const best = [...rows].sort((a, b) => starRate(b, 3) - starRate(a, 3))[0];
  const most = [...rows].sort((a, b) => b.usageRate - a.usageRate)[0];
  return best === most ? (
    <>
      <b>{most.label}</b> is in {oneIn(most.usageRate)} attacks and lands 3 stars in{" "}
      {of100(most)} of every 100, more than any other army.
    </>
  ) : (
    <>
      <b>{most.label}</b> is in {oneIn(most.usageRate)} attacks. <b>{best.label}</b> lands
      3 stars most: {of100(best)} in every 100, to {most.label}’s {of100(most)}.
    </>
  );
}

/** "1.8 below average": a row's gap from the average 3-star rate, in points. */
const gapWords = (gap: number) => {
  const points = Math.abs(gap * 100).toFixed(1);
  return points === "0.0"
    ? "at average"
    : `${points} ${gap > 0 ? "above" : "below"} average`;
};

/** One block a point, the last cut to its fraction, so 1.2 and 1.9 differ. */
function Blocks({ points }: { points: number }) {
  if (points <= 0) return null;
  const whole = Math.floor(points);
  const part = points - whole;
  return Array.from({ length: whole + (part >= 0.1 ? 1 : 0) }, (_, i) => (
    <i
      key={i}
      style={{ "--i": i, "--w": i < whole ? 1 : part.toFixed(2) } as CSSProperties}
    />
  ));
}

/** The win ladder: every army against the average 3-star rate. Each block is
 *  one point better (green, right) or worse (red, left); tap a row for more. */
export function WinLadder({
  rows: all,
  avg,
  onOpen,
  canOpen,
  lit,
  picked,
  onPick,
}: {
  rows: ArmyRow[];
  avg: number;
  onOpen: (key: string) => void;
  canOpen: (row: ArmyRow) => boolean;
  lit: string | null;
  picked: string | null;
  onPick: (key: string | null) => void;
}) {
  // An open row closes on Escape or a tap anywhere outside the ladder.
  const figure = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!picked) return;
    const key = (e: KeyboardEvent) => e.key === "Escape" && onPick(null);
    const tap = (e: PointerEvent) =>
      figure.current?.contains(e.target as Node) || onPick(null);
    document.addEventListener("keydown", key);
    document.addEventListener("pointerdown", tap);
    return () => {
      document.removeEventListener("keydown", key);
      document.removeEventListener("pointerdown", tap);
    };
  }, [picked, onPick]);
  // An opened row's details come into view, clear of the phone's tab bar.
  useEffect(() => {
    if (!picked) return;
    const card = figure.current?.querySelector(".ld-card");
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    card?.scrollIntoView({ block: "nearest", behavior: still ? "auto" : "smooth" });
  }, [picked]);
  // Armies under half a percent of attacks have too few battles for a fair rate.
  const rows = all
    .filter((r) => r.usageRate >= 0.005)
    .sort((a, b) => starRate(b, 3) - starRate(a, 3));
  if (rows.length < 3) return null;
  const points = (row: ArmyRow) => (starRate(row, 3) - avg) * 100;
  const span = Math.max(3, ...rows.map((row) => Math.ceil(Math.abs(points(row)))));
  return (
    <figure
      ref={figure}
      className="ld"
      style={{ "--span": span } as CSSProperties}
      aria-label={`Each army's 3-star rate against the ${pct(avg)} average.`}
    >
      <figcaption className="ld-title t-title">
        How often each army lands 3 stars
      </figcaption>
      <p className="ld-head t-small" aria-hidden="true">
        <span className="ld-worse">Worse</span>
        <span className="ld-avg">Average {pct(avg)}</span>
        <span className="ld-better">Better</span>
        <span className="ld-rate-h">3-star rate</span>
      </p>
      <ol className="ld-rows">
        {rows.map((row) => {
          const d = points(row);
          const open = row.key === picked;
          const rate = starRate(row, 3);
          return (
            <li key={row.key} className={row.key === lit ? "lit" : undefined}>
              <button
                type="button"
                className="ld-row"
                aria-expanded={open}
                aria-label={`${row.label}: ${Math.round(rate * 100)} of 100 attacks land 3 stars, ${gapWords(rate - avg)}; used in ${oneIn(row.usageRate)} attacks`}
                onClick={() => onPick(open ? null : row.key)}
              >
                <Face unitKey={row.key} size={48} />
                <span className="ld-name">
                  <b>{row.label}</b>
                  <span>{oneIn(row.usageRate)} attacks</span>
                </span>
                <span className="ld-meter" aria-hidden="true">
                  <span className="ld-l">
                    <Blocks points={-d} />
                  </span>
                  <span className="ld-mid" />
                  <span className="ld-r">
                    <Blocks points={d} />
                  </span>
                </span>
                <span className="ld-rate">
                  <b className="t-num">{pct(rate)}</b>
                  {/* Each row says its own gap, so it reads after the header scrolls away. */}
                  <span className={d > 0 ? "up" : d < 0 ? "down" : undefined}>
                    {gapWords(rate - avg)}
                  </span>
                </span>
                <span className="ld-chev" aria-hidden="true">
                  <Icon name="down" />
                </span>
              </button>
              {open ? (
                <div className="ld-card" role="status">
                  <MedalStrip row={row} avg={avg} />
                  <MedalKey />
                  <span>
                    {pct(rate)} 3-star · {pct(row.usageRate)} of attacks ·{" "}
                    {num(row.usageCount)} battles
                  </span>
                  {canOpen(row) ? (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => onOpen(row.key)}
                    >
                      Variants
                    </button>
                  ) : null}
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
    </figure>
  );
}
