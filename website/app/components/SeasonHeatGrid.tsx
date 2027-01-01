import "../season-heat.css";

import type { HeatCell } from "../lib/dashboard-cards";
import { heatStep } from "../lib/dashboard-cards";
import { formatNumber } from "../lib/number-format";

// The Season heat map in its one form, for the dashboard, the player page
// and a profile alike: a week to a row, each row named by its first day,
// each day's result in its cell, coloured against the player's own Season
// from worst (plain stone) to best (ember). Today says so and the days to come are
// dotted outlines. A day that lost trophies shows its figure in red, as
// relative colours can't say so.

const sign = (value: number) => (value > 0 ? "+" : value < 0 ? "−" : "");

function shown(value: number): string {
  const size = Math.abs(value);
  return `${value < 0 ? "−" : ""}${size < 1000 ? formatNumber(size) : `${(size / 1000).toFixed(1)}k`}`;
}

export function heatResult(cell: HeatCell): string {
  if (cell.kind === "today") return "today, not finished yet";
  if (cell.kind === "future") return "not played yet";
  if (cell.kind === "missing" || cell.value === null) return "no data";
  if (cell.kind === "shield") return "no battles";
  return `${sign(cell.value)}${formatNumber(Math.abs(cell.value))}`;
}

export function SeasonHeatGrid({
  cells,
  label,
  loss,
  picked = null,
  onPick,
  onPoint,
}: {
  cells: HeatCell[];
  label: string;
  /** The values are each day's net change, so a negative one is a day that
   *  lost trophies, named by the class is-loss, which shows its figure in red
   *  on the two palest steps; on a richer step red can't be read, so the
   *  minus sign alone marks it. */
  loss: boolean;
  picked?: number | null;
  onPick?: (day: number) => void;
  onPoint?: (day: number | null) => void;
}) {
  return (
    <div className="season-heat">
      <ol className="season-heat-days" aria-label={label}>
        {cells.map((cell) => {
          const step = cell.shade === null ? null : heatStep(cell.shade);
          const lost =
            loss &&
            cell.kind === "played" &&
            (cell.value ?? 0) < 0 &&
            (step === null || step <= 1);
          const text =
            cell.kind === "today"
              ? "Today"
              : cell.kind === "future"
                ? ""
                : cell.value === null || cell.kind === "missing"
                  ? "–"
                  : shown(cell.value);
          const name = `Day ${cell.day}: ${heatResult(cell)}`;
          return (
            <li
              key={cell.day}
              className={`season-heat-${cell.kind}${lost ? " is-loss" : ""}`}
              style={
                step === null
                  ? undefined
                  : ({
                      "--heat": `var(--cl-heat-${step})`,
                      "--heat-text": `var(--cl-heat-${step}-text, var(--cl-heat-text))`,
                    } as React.CSSProperties)
              }
            >
              {cell.day % 7 === 1 ? (
                <span className="season-heat-week" aria-hidden="true">
                  D<span>ay </span>
                  {cell.day}
                </span>
              ) : null}
              {onPick ? (
                <button
                  type="button"
                  aria-pressed={picked === cell.day}
                  aria-label={name}
                  onClick={() => onPick(cell.day)}
                  onMouseEnter={() => onPoint?.(cell.day)}
                  onMouseLeave={() => onPoint?.(null)}
                  onFocus={() => onPoint?.(cell.day)}
                  onBlur={() => onPoint?.(null)}
                >
                  {text}
                </button>
              ) : (
                <>
                  <span className="sr-only">{name}</span>
                  <span aria-hidden="true">{text}</span>
                </>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

export function HeatKey() {
  return (
    <span className="season-heat-key">
      <span className="sr-only">
        Coloured against the player's own Season: best days deep ember, worst plain.
      </span>
      <span className="season-heat-scale" aria-hidden="true">
        vs own Season: worst
        <span className="season-heat-ramp">
          {[0, 1, 2, 3, 4].map((step) => (
            <i key={step} style={{ background: `var(--cl-heat-${step})` }} />
          ))}
        </span>
        best
      </span>
    </span>
  );
}

export function HeatFoot({
  readout,
  fallback = null,
  children,
}: {
  readout: React.ReactNode;
  fallback?: React.ReactNode;
  children: React.ReactNode;
}) {
  const line = readout || fallback;
  return (
    <p className="season-heat-foot" aria-live="polite">
      {line ? (
        <span className={`season-heat-readout${readout ? "" : " is-fallback"}`}>
          {line}
        </span>
      ) : null}
      <span className={readout ? "is-covered" : undefined}>{children}</span>
    </p>
  );
}
