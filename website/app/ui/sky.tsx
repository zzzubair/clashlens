import { useId, type ReactNode } from "react";

// 4x4 ordered (Bayer) dither: a cell is filled when its threshold is below
// the level, so level 0 is empty and level 16 is solid.
const BAYER = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
const LEVELS = [1, 2, 4, 6, 8, 10, 12, 14];

/** A pixel-dithered edge where the sky meets the page: rows of the page
 *  colour getting denser until it is solid. */
export function DitherEdge({
  px = 3,
  step = 6,
  color = "var(--bg)",
  flip = false,
}: {
  px?: number;
  step?: number;
  color?: string;
  flip?: boolean;
}) {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const height = LEVELS.length * step;
  return (
    <svg
      className="dither-edge"
      width="100%"
      height={height}
      aria-hidden="true"
      focusable="false"
      shapeRendering="crispEdges"
      style={flip ? { transform: "scaleY(-1)" } : undefined}
    >
      <defs>
        {LEVELS.map((level) => (
          <pattern
            key={level}
            id={`${uid}-${level}`}
            width={px * 4}
            height={px * 4}
            patternUnits="userSpaceOnUse"
          >
            <g style={{ fill: color }}>
              {BAYER.map((t, i) =>
                t < level ? (
                  <rect
                    key={i}
                    x={(i % 4) * px}
                    y={Math.floor(i / 4) * px}
                    width={px}
                    height={px}
                  />
                ) : null,
              )}
            </g>
          </pattern>
        ))}
      </defs>
      {LEVELS.map((level, i) => (
        <rect
          key={level}
          x="0"
          y={i * step}
          width="100%"
          height={step}
          fill={`url(#${uid}-${level})`}
        />
      ))}
    </svg>
  );
}

// Pixel stars for the night sky, from a fixed seed so server and browser
// draw the same sky.
function Stars() {
  let seed = 11;
  const rand = () => {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  };
  const stars = [];
  for (let i = 0; i < 46; i++) {
    const x = rand() * 100;
    const y = rand() * 92;
    const big = rand() > 0.86;
    stars.push(
      <rect
        key={i}
        x={`${x.toFixed(2)}%`}
        y={`${y.toFixed(2)}%`}
        width={big ? 3 : 2}
        height={big ? 3 : 2}
      />,
    );
  }
  return (
    <svg
      className="sky-stars"
      width="100%"
      height="100%"
      aria-hidden="true"
      focusable="false"
      shapeRendering="crispEdges"
    >
      <g fill="#ffffff">{stars}</g>
    </svg>
  );
}

/** The masthead pages open with: content on solid sky (day blue, or night
 *  with stars). Only the hero pages (front page, player, home) dither down
 *  into the page; the rest end in a short straight band. */
export function Sky({
  children,
  className = "",
  hero = false,
}: {
  children: ReactNode;
  className?: string;
  hero?: boolean;
}) {
  return (
    <div className={`sky${hero ? " sky-hero" : ""} ${className}`}>
      <Stars />
      <div className="sky-content">{children}</div>
      {hero ? <DitherEdge /> : null}
    </div>
  );
}
