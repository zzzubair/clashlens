import { hourLabel, signed, type LeagueFigure, type WrappedDay } from "../lib/wrapped";

const LABEL_EDGE = 28;
const LABEL_GAP = 58;

export function labelPlaces(average: number, you: number, width: number) {
  const inside = (x: number, edge: number) => Math.min(width - edge, Math.max(edge, x));
  const places = { average: inside(average, LABEL_EDGE), you: inside(you, LABEL_EDGE) };
  if (Math.abs(places.average - places.you) >= LABEL_GAP) return places;
  const middle = inside((average + you) / 2, LABEL_EDGE + LABEL_GAP / 2);
  const side = average <= you ? LABEL_GAP / 2 : -LABEL_GAP / 2;
  return { average: middle - side, you: middle + side };
}

export function Histogram({
  figure,
  format,
  label,
  beats,
}: {
  figure: LeagueFigure;
  format: (value: number) => string;
  label: string;
  beats: string | null;
}) {
  const width = 600;
  const height = 150;
  const top = 36;
  const buckets = figure.histogram;
  const most = Math.max(1, ...buckets.map((bucket) => bucket.count));
  const step = width / buckets.length;
  const first = buckets[0]?.from ?? 0;
  const ends = {
    low: `Under ${format(buckets[0]?.to ?? 0)}`,
    high: `${format(buckets.at(-1)?.from ?? 0)} and up`,
  };
  const spread =
    buckets.length === 1
      ? "The one bar holds all finishes."
      : `The first bar is everyone ${ends.low.toLowerCase()}, the last everyone on ${ends.high}.`;
  const last = buckets.at(-1)?.to ?? 1;
  const averageX = ((figure.average - first) / (last - first || 1)) * width;
  const you = figure.bucket;
  const labels =
    you === null
      ? { average: Math.min(width - LABEL_EDGE, Math.max(LABEL_EDGE, averageX)), you: 0 }
      : labelPlaces(averageX, you * step + step / 2, width);
  const youLine =
    figure.yours === null
      ? ""
      : ` You: ${format(figure.yours)}${beats === null ? "" : `. ${beats}`}.`;
  return (
    <figure className="wr-chart">
      <svg
        viewBox={`0 0 ${width} ${height + 32}`}
        role="img"
        aria-label={`${label} of ${figure.players.toLocaleString("en-US")} players. Average ${format(figure.average)}.${youLine} ${spread}`}
      >
        {buckets.map((bucket, index) => {
          const barHeight = Math.max(
            bucket.count ? 2 : 0,
            (bucket.count / most) * (height - top),
          );
          return (
            <rect
              key={index}
              className={index === you ? "wr-bar wr-bar-you" : "wr-bar"}
              x={index * step + 1}
              y={height - barHeight}
              width={Math.max(1, step - 2)}
              height={barHeight}
            />
          );
        })}
        {averageX >= 0 && averageX <= width ? (
          <g className="wr-average">
            <line x1={averageX} x2={averageX} y1={top - 6} y2={height} />
            <text x={labels.average} y={top - 16} textAnchor="middle">
              Avg
            </text>
          </g>
        ) : null}
        {you !== null ? (
          <text className="wr-you" x={labels.you} y={20} textAnchor="middle">
            You
          </text>
        ) : null}
        <text className="wr-axis" x={0} y={height + 26}>
          {buckets.length === 1 ? "All finishes" : ends.low}
        </text>
        {buckets.length === 1 ? null : (
          <text className="wr-axis" x={width} y={height + 26} textAnchor="end">
            {ends.high}
          </text>
        )}
      </svg>
    </figure>
  );
}

const STATE_WORDS = {
  unplayed: "no battles",
  missing: "no saved result",
  outside: "outside Legend I",
} as const;

export function RhythmStrip({
  days,
  best,
  worst,
}: {
  days: WrappedDay[];
  best: number | null;
  worst: number | null;
}) {
  const width = 560;
  const half = 60;
  const most = Math.max(1, ...days.map((day) => Math.abs(day.netChange ?? 0)));
  const step = width / days.length;
  return (
    <figure className="wr-chart">
      <svg viewBox={`0 0 ${width} ${half * 2 + 20}`} aria-hidden="true">
        <line className="wr-zero" x1={0} x2={width} y1={half} y2={half} />
        {days.map((day, index) => {
          const x = index * step + 2;
          const barWidth = step - 4;
          if (day.state !== "played" || day.netChange === null) {
            return (
              <rect
                key={day.day}
                className={`wr-day-${day.state === "played" ? "missing" : day.state}`}
                x={x}
                y={half - 5}
                width={barWidth}
                height={10}
              />
            );
          }
          const size = Math.max(2, (Math.abs(day.netChange) / most) * (half - 4));
          const mark =
            day.day === best ? " wr-day-best" : day.day === worst ? " wr-day-worst" : "";
          return (
            <rect
              key={day.day}
              className={`${day.netChange >= 0 ? "wr-day-up" : "wr-day-down"}${mark}`}
              x={x}
              y={day.netChange >= 0 ? half - size : half}
              width={barWidth}
              height={size}
            />
          );
        })}
        {[1, 7, 14, 21, 28].map((number) => (
          <text
            key={number}
            className="wr-axis"
            x={(number - 0.5) * step}
            y={half * 2 + 16}
            textAnchor="middle"
          >
            {number}
          </text>
        ))}
      </svg>
      <ol className="sr-only">
        {days.map((day) => (
          <li key={day.day}>
            Day {day.day}:{" "}
            {day.state === "played"
              ? day.netChange === null
                ? "result not known"
                : signed(day.netChange)
              : STATE_WORDS[day.state]}
          </li>
        ))}
      </ol>
    </figure>
  );
}

export function HourBars({
  hours,
  busiest,
}: {
  hours: number[];
  busiest: number | null;
}) {
  const width = 576;
  const height = 110;
  const most = Math.max(1, ...hours);
  const step = width / 24;
  return (
    <figure className="wr-chart">
      <svg viewBox={`0 0 ${width} ${height + 32}`} aria-hidden="true">
        {hours.map((count, hour) => {
          const barHeight = Math.max(count ? 2 : 0, (count / most) * height);
          return (
            <rect
              key={hour}
              className={hour === busiest ? "wr-bar wr-bar-you" : "wr-bar"}
              x={hour * step + 2}
              y={height - barHeight}
              width={step - 4}
              height={barHeight}
            />
          );
        })}
        {[0, 6, 12, 18].map((hour) => (
          <text key={hour} className="wr-axis" x={hour * step + 2} y={height + 26}>
            {hourLabel(hour)}
          </text>
        ))}
      </svg>
      <div className="sr-only">
        <table>
          <caption>Attacks by hour</caption>
          <tbody>
            {hours.map((count, hour) => (
              <tr key={hour}>
                <th scope="row">{hourLabel(hour)}</th>
                <td>{count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}

export function StarSplit({ stars, label }: { stars: (number | null)[]; label: string }) {
  if (stars.some((count) => count === null)) return null;
  const counts = stars as number[];
  const total = counts.reduce((sum, value) => sum + value, 0);
  if (total === 0) return null;
  return (
    <div
      className="wr-stars"
      role="img"
      aria-label={`${label}: ${counts.map((count, star) => `${count} ${star}-star`).join(", ")}`}
    >
      {counts.map((count, star) =>
        count ? (
          <span
            key={star}
            className={`wr-star-${star}`}
            style={{ flexGrow: count }}
            title={`${star}★ ${count}`}
          >
            {count / total >= 0.08 ? `${star}★` : ""}
          </span>
        ) : null,
      )}
    </div>
  );
}
