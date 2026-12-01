import type { CSSProperties, ReactNode } from "react";
import { Link } from "react-router";
import { num } from "./parts";
import "./pixel.css";

/* Clash Lens's own pieces, drawn on a pixel grid: the star, the podium and
   the ranking row. The design-system page shows each one. */

// A five-point star on a 5×5 grid, one path of whole pixels.
const STAR =
  "M2 0h1v1H2zM0 1h5v1H0zM1 2h3v1H1zM1 3h1v1H1zM3 3h1v1H3zM0 4h1v1H0zM4 4h1v1H4z";

/** One star, earned (gold) or not (the track colour); `px` is one pixel's size. */
export function PixelStar({ on = true, px = 2 }: { on?: boolean; px?: number }) {
  return (
    <svg
      className={`pstar${on ? " on" : ""}`}
      width={5 * px}
      height={5 * px}
      viewBox="0 0 5 5"
      shapeRendering="crispEdges"
      aria-hidden="true"
      focusable="false"
    >
      <path d={STAR} />
    </svg>
  );
}

/** Three stars, `count` of them earned. */
export function StarRow({ count, px = 2 }: { count: number; px?: number }) {
  return (
    <span
      className="stars"
      role="img"
      aria-label={`${count} star${count === 1 ? "" : "s"}`}
    >
      {[0, 1, 2].map((i) => (
        <PixelStar key={i} on={i < count} px={px} />
      ))}
    </span>
  );
}

export type PodiumPlace = {
  key: string;
  /** Where the place leads, or what it opens. */
  to?: string;
  onOpen?: () => void;
  title: string;
  value: ReactNode;
  /** A short line under the value: a gap, or a rate. */
  note?: ReactNode;
  /** Art that stands on the block (an army's troops). */
  art?: ReactNode;
  /** Read out in place of the visible parts. */
  label: string;
};

/** The top three on stepped blocks, second–first–third, standing on the
 *  page's horizon. Each place is a link. */
export function Podium({ places, label }: { places: PodiumPlace[]; label: string }) {
  const order = [1, 0, 2].filter((i) => places[i]);
  return (
    <ol className="podium" aria-label={label}>
      {order.map((i) => {
        const p = places[i];
        return (
          <li key={p.key} className={`pd pd-${i + 1}`} value={i + 1}>
            {p.to ? (
              <Link to={p.to} prefetch="intent" className="pd-link" aria-label={p.label}>
                <PodiumFace place={p} n={i + 1} />
              </Link>
            ) : (
              <button
                type="button"
                className="pd-link"
                aria-label={p.label}
                onClick={p.onOpen}
              >
                <PodiumFace place={p} n={i + 1} />
              </button>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function PodiumFace({ place: p, n }: { place: PodiumPlace; n: number }) {
  return (
    <>
      <span className="pd-top" aria-hidden="true">
        {p.art ?? <b className="t-num">{n}</b>}
      </span>
      <span className="pd-block" aria-hidden="true">
        <span className="pd-name ellipsis">{p.title}</span>
        <span className="pd-value t-num">{p.value}</span>
        {p.note ? <span className="pd-note">{p.note}</span> : null}
      </span>
    </>
  );
}

export type Rung = {
  key: string;
  to: string;
  rank: number;
  name: string;
  trophies: number;
  /** Trophies at the day's start; the rest of the rail is today, dithered. */
  start?: number | null;
  change?: ReactNode;
};

/** A ranking row whose rail is a bar: trophies above the Season's 5,000 start,
 *  against the leader's. Solid up to where the day began, dithered for today. */
export function RungList({
  rungs,
  top,
  floor = 5000,
  start,
  onKeyDown,
}: {
  rungs: Rung[];
  /** The leader's trophies: a full rail. */
  top: number;
  floor?: number;
  start?: number;
  onKeyDown?: React.KeyboardEventHandler<HTMLOListElement>;
}) {
  const span = Math.max(1, top - floor);
  const at = (v: number) => Math.max(0, Math.min(1, (v - floor) / span)) * 100;
  return (
    <ol className="rungs" start={start} onKeyDown={onKeyDown}>
      {rungs.map((r) => {
        const now = at(r.trophies);
        const begin = r.start == null ? now : at(r.start);
        const lo = Math.min(now, begin);
        return (
          <li key={r.key}>
            <Link to={r.to} prefetch="intent" className="rung">
              <span className="rung-n t-num">{r.rank}</span>
              <span className="rung-name ellipsis">{r.name}</span>
              <span className="rung-change">{r.change}</span>
              <span className="rung-tr t-num">{num(r.trophies)}</span>
              <span
                className="rung-rail"
                aria-hidden="true"
                style={
                  {
                    "--lo": `${lo}%`,
                    "--hi": `${Math.max(now, begin)}%`,
                  } as CSSProperties
                }
              >
                <i className="rung-track" />
                <i className="rung-solid" />
                <i className="rung-today" />
              </span>
            </Link>
          </li>
        );
      })}
    </ol>
  );
}
