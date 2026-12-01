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
            ) : p.onOpen ? (
              <button
                type="button"
                className="pd-link"
                aria-label={p.label}
                aria-haspopup="dialog"
                onClick={p.onOpen}
              >
                <PodiumFace place={p} n={i + 1} />
              </button>
            ) : (
              <span className="pd-link" role="img" aria-label={p.label}>
                <PodiumFace place={p} n={i + 1} />
              </span>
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
  change?: ReactNode;
  /** The signed-in player's own row: its blocks are orange. */
  you?: boolean;
};

/** Ranking rows as a race to first: each rail is one shared trophy scale
 *  ending at the leader's total (the gold line). The blue blocks are the
 *  player; the track after them is the climb still to first, labelled. */
export function RungList({
  rungs,
  top,
  topLabel,
  start,
  onKeyDown,
  changeLabel = "Today",
}: {
  changeLabel?: string;
  rungs: Rung[];
  /** The leader's trophies: the right end of every rail. */
  top: number;
  topLabel: string;
  start?: number;
  onKeyDown?: React.KeyboardEventHandler<HTMLOListElement>;
}) {
  const low = Math.min(top, ...rungs.map((r) => r.trophies));
  const floor = low - Math.max(4, (top - low) * 0.15);
  const at = (v: number) =>
    Math.max(0, Math.min(1, (v - floor) / Math.max(1, top - floor))) * 100;
  return (
    <div className="rungs-wrap">
      <p className="rungs-head t-small" aria-hidden="true">
        <span className="rh-top">{topLabel}</span>
        <span className="rh-today">{changeLabel}</span>
        <span className="rh-tr">Trophies</span>
      </p>
      <ol className="rungs" start={start} onKeyDown={onKeyDown}>
        {rungs.map((r) => {
          // The leader's own rail is full: nothing to close, so no label.
          const behind = top > r.trophies ? `${num(top - r.trophies)} behind` : "";
          // A gap too narrow for its label has the label beside the rail instead.
          const tight = 100 - at(r.trophies) < 30;
          return (
            <li key={r.key} className={r.you ? "is-you" : undefined}>
              <Link to={r.to} prefetch="intent" className="rung">
                <span className="rung-n t-num">{r.rank}</span>
                <span className="rung-name ellipsis">
                  {r.name}
                  {r.you ? <span className="sr"> (you)</span> : null}
                </span>
                <span className="rung-change">{r.change}</span>
                <span className="rung-tr t-num">{num(r.trophies)}</span>
                <span
                  className="rung-rail"
                  aria-hidden="true"
                  style={{ "--at": `${at(r.trophies)}%` } as CSSProperties}
                >
                  <i className="rung-bar" />
                  {/* The gap says its own size, inside it when it fits. */}
                  <span className="rung-gap t-small">
                    {tight ? null : <span className="rung-in">{behind}</span>}
                  </span>
                  <i className="rung-goal" />
                </span>
                <span className={`rung-behind t-small${tight ? " tight" : ""}`}>
                  {behind}
                </span>
              </Link>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** A player's total as one gold step standing on the horizon, their place on
 *  top of it, the way a podium shows first. */
export function TrophyStep({
  place,
  value,
  children,
}: {
  /** Above the step: the live place, or nothing. */
  place?: ReactNode;
  value: ReactNode;
  /** Under the total: "trophies", today's change. */
  children?: ReactNode;
}) {
  return (
    <div className="tstep">
      <span className="tstep-place">{place}</span>
      <span className="tstep-block">
        <span className="tstep-value t-num">{value}</span>
        <span className="tstep-sub">{children}</span>
      </span>
    </div>
  );
}
