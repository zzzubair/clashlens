import { useEffect, useRef, useState, type CSSProperties } from "react";
import { starCount, starRate, type ArmyRow } from "../lib/army-stats";
import { unitArt } from "./army-art";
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
export function MedalKey({ few = false }: { few?: boolean }) {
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

const NAME_H = 17;

/** Each name's offset from its marker's corner, for the names that find a clear spot. */
function placeNames(
  points: Array<{ key: string; label: string; x: number; y: number }>,
  size: { w: number; h: number },
  line: number,
  r: number,
) {
  type Box = { l: number; t: number; r: number; b: number };
  const hits = (a: Box, b: Box) => a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b;
  const at = points.map((p) => ({
    ...p,
    px: (p.x / 100) * size.w,
    py: (p.y / 100) * size.h,
  }));
  const taken: Box[] = at.map(({ px, py }) => ({
    l: px - r,
    t: py - r,
    r: px + r,
    b: py + r,
  }));
  // The average line runs the plot's width; no name sits on it.
  const ly = (line / 100) * size.h;
  taken.push({ l: -Infinity, t: ly - 3, r: Infinity, b: ly + 3 });
  const placed = new Map<string, { left: number; top: number }>();
  const g = r + 5;
  for (const { key, label, px, py } of at) {
    // About 7.4 pixels a letter at the names' 13px size, plus padding.
    const w = label.length * 7.4 + 8;
    const spots: Box[] = [
      { l: px + g, t: py - NAME_H / 2, r: 0, b: 0 },
      { l: px - g - w, t: py - NAME_H / 2, r: 0, b: 0 },
      { l: px - w / 2, t: py - g - NAME_H, r: 0, b: 0 },
      { l: px - w / 2, t: py + g, r: 0, b: 0 },
      { l: px - r, t: py - g - NAME_H, r: 0, b: 0 },
      { l: px - r, t: py + g, r: 0, b: 0 },
      { l: px + r - w, t: py - g - NAME_H, r: 0, b: 0 },
      { l: px + r - w, t: py + g, r: 0, b: 0 },
    ].map((s) => ({ ...s, r: s.l + w, b: s.t + NAME_H }));
    const spot = spots.find(
      (s) =>
        s.l >= -36 &&
        s.r <= size.w + 8 &&
        s.t >= -6 &&
        s.b <= size.h + 6 &&
        !taken.some((t) => hits(s, t)),
    );
    if (!spot) continue;
    taken.push(spot);
    placed.set(key, { left: spot.l - (px - r), top: spot.t - (py - r) });
  }
  return placed;
}

/** Usage across, 3-star rate up, each army drawn as itself: the popular
 *  ones to the right, the ones that land triples on top. */
export function WinMap({
  rows: all,
  avg,
  scale,
  onOpen,
  canOpen,
  lit,
  picked,
  onPick,
}: {
  rows: ArmyRow[];
  avg: number;
  scale: number;
  onOpen: (key: string) => void;
  canOpen: (row: ArmyRow) => boolean;
  lit: string | null;
  picked: string | null;
  onPick: (key: string | null) => void;
}) {
  // The plot's size in pixels, so names can be placed clear of each other.
  const plot = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 900, h: 380 });
  useEffect(() => {
    const el = plot.current;
    if (!el) return;
    const read = () => setSize({ w: el.clientWidth, h: el.clientHeight });
    read();
    const watch = new ResizeObserver(read);
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  // An open card closes on Escape or a tap anywhere outside the chart.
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
  // Armies under half a percent of attacks have too few battles for a fair rate.
  const rows = all.filter((r) => r.usageRate >= 0.005);
  if (rows.length < 3) return null;
  const r = size.w < 520 ? 13 : 18;
  const rates = rows.map((row) => starRate(row, 3));
  const lo = Math.max(0, Math.floor((Math.min(...rates, avg) - 0.02) * 20) / 20);
  const hi = Math.min(1, Math.ceil((Math.max(...rates, avg) + 0.02) * 20) / 20);
  const y = (v: number) => (1 - (v - lo) / (hi - lo)) * 100;
  const x = (v: number) => (v / scale) * 100;
  // Name the standouts first: the most used army and the best and worst 3-star rates, then the next most used.
  const byUse = [...rows].sort((a, b) => b.usageRate - a.usageRate);
  const byRate = [...rows].sort((a, b) => starRate(b, 3) - starRate(a, 3));
  const order = [
    ...new Set(
      [byUse[0], byRate[0], byRate[byRate.length - 1], ...byUse.slice(1)].map(
        (row) => row.key,
      ),
    ),
  ];
  const focus = lit ?? picked;
  // An army under the cutoff still shows while its row is lit or picked, held inside the plot.
  const extra = rows.some((row) => row.key === focus)
    ? null
    : (all.find((row) => row.key === focus && row.usageCount > 0) ?? null);
  const shown = rows.find((row) => row.key === focus) ?? extra;
  const inside = (v: number) => Math.min(100, Math.max(0, y(v)));
  const places = placeNames(
    order.map((key) => {
      const row = rows.find((one) => one.key === key)!;
      return { key, label: row.label, x: x(row.usageRate), y: y(starRate(row, 3)) };
    }),
    size,
    y(avg),
    r,
  );
  return (
    <figure
      ref={figure}
      className="wm"
      style={{ "--r": `${r}px` } as CSSProperties}
      aria-label={`Each army by how often it is used and how often it lands 3 stars. Average 3-star rate ${pct(avg)}.`}
    >
      <figcaption className="wm-answer">
        {/* The chart's answer, said first. */}
        <b>{byRate[0].label}</b> lands 3 stars most often, {pct(starRate(byRate[0], 3))}.
        {byRate[0] === byUse[0] ? (
          <> It is also the most used.</>
        ) : (
          <>
            {" "}
            The most used, <b>{byUse[0].label}</b>, lands {pct(starRate(byUse[0], 3))}.
          </>
        )}
      </figcaption>
      <div className="wm-frame">
        <span className="wm-axis-y t-small">3-star rate</span>
        <div className="wm-plot" ref={plot}>
          <span className="wm-avg" style={{ top: `${y(avg)}%` }}>
            <span className="wm-avg-n t-small">{pct(avg)}</span>
            <span className="wm-zone up t-small">Above average</span>
            <span className="wm-zone down t-small">Below average</span>
          </span>
          <span className="wm-y t-small" style={{ top: 0 }}>
            {Math.round(hi * 100)}%
          </span>
          <span className="wm-y t-small" style={{ top: "100%" }}>
            {Math.round(lo * 100)}%
          </span>
          {rows.map((row) => {
            const rate = starRate(row, 3);
            const tone = rate > avg ? "good" : rate < avg ? "bad" : "";
            const on = row.key === lit || row.key === picked;
            return (
              <button
                key={row.key}
                type="button"
                className={`wm-dot ${tone}${on ? " lit" : ""}`}
                style={{ left: `${x(row.usageRate)}%`, top: `${y(rate)}%` }}
                aria-label={`${row.label}: ${pct(row.usageRate)} of attacks, ${pct(rate)} 3-star`}
                aria-pressed={row.key === picked}
                onClick={() => onPick(row.key === picked ? null : row.key)}
              >
                <Face unitKey={row.key} size={2 * r} />
                {places.has(row.key) && !on ? (
                  <span className="wm-name" style={places.get(row.key)}>
                    {row.label}
                  </span>
                ) : null}
              </button>
            );
          })}
          {extra ? (
            <span
              className="wm-dot wm-few lit"
              style={{
                left: `${x(extra.usageRate)}%`,
                top: `${inside(starRate(extra, 3))}%`,
              }}
              aria-hidden="true"
            >
              <Face unitKey={extra.key} size={2 * r} />
            </span>
          ) : null}
          {shown ? (
            <div
              className={`wm-pop${x(shown.usageRate) > 55 ? " flip" : ""}${inside(starRate(shown, 3)) > 60 ? " up" : ""}`}
              style={{
                left: `${x(shown.usageRate)}%`,
                top: `${inside(starRate(shown, 3))}%`,
              }}
              role="status"
            >
              <b>{shown.label}</b>
              <MedalStrip row={shown} avg={avg} />
              <span>
                {pct(starRate(shown, 3))} 3-star · {pct(shown.usageRate)} of attacks
              </span>
              <span className="muted">
                {num(shown.usageCount)} battles
                {shown === extra ? ", too few to place fairly" : ""}
              </span>
              {canOpen(shown) && shown.key === picked ? (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => onOpen(shown.key)}
                >
                  Variants
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>
      <div className="wm-x t-small">
        <span>0%</span>
        <span className="t-label">Share of attacks</span>
        <span>{Math.round(scale * 100)}%</span>
      </div>
    </figure>
  );
}
