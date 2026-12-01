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
    const y = rand() * 48;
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

// Pixel clouds for the day sky: a few rows of whole pixels each.
const CLOUD = "M5 0h6v1H5zM3 1h10v1H3zM2 2h14v1H2zM0 3h20v1H0zM0 4h22v1H0z";
const CLOUD_BASE = "M1 5h20v1H1z";
function Clouds() {
  return (
    <svg
      className="sky-clouds"
      width="100%"
      height="100%"
      aria-hidden="true"
      focusable="false"
    >
      {[
        { x: "6%", y: 26, s: 4 },
        { x: "71%", y: 14, s: 5 },
        { x: "88%", y: 92, s: 3 },
      ].map((c, i) => (
        <svg
          key={i}
          x={c.x}
          y={c.y}
          width={22 * c.s}
          height={6 * c.s}
          viewBox="0 0 22 6"
          shapeRendering="crispEdges"
          overflow="visible"
        >
          <path d={CLOUD} className="cloud-top" />
          <path d={CLOUD_BASE} className="cloud-base" />
        </svg>
      ))}
    </svg>
  );
}

/** The masthead pages open with. A plain one is the sky's top colour. A
 *  `hero` one is a whole dawn: it pales through dithered bands toward a gold
 *  horizon, then dithers down into the page, and what stands at its foot
 *  (a podium) stands on that ground. */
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
      {hero ? (
        <div className="sky-bands" aria-hidden="true">
          <Clouds />
          <DitherEdge color="var(--sky-2)" step={3} />
          <i className="sky-band b2" />
          <DitherEdge color="var(--sky-3)" step={3} />
          <i className="sky-band b3" />
          <DitherEdge color="var(--sky-4)" step={3} />
          <i className="sky-band b4" />
          <DitherEdge />
        </div>
      ) : null}
      <div className="sky-content">{children}</div>
    </div>
  );
}
