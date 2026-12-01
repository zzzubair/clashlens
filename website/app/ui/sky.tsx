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
        { x: "44%", y: 6, s: 4 },
        { x: "80%", y: 24, s: 3 },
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

/** The dawn's foot: dithered bands paling to a gold-pink line, then the page. */
function Horizon({ className }: { className: string }) {
  return (
    <div className={className} aria-hidden="true">
      <DitherEdge color="var(--sky-3)" step={3} />
      <i className="sky-band b3" />
      <DitherEdge color="var(--sky-4)" step={3} />
      <i className="sky-band b4" />
      <DitherEdge />
    </div>
  );
}

/** The masthead pages open with. A plain one is a band of sky ending on a
 *  short dithered horizon. A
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
      {hero ? <Clouds /> : null}
      {hero ? <Horizon className="sky-bands" /> : null}
      <div className="sky-content">{children}</div>
      {hero ? null : <Horizon className="sky-horizon" />}
    </div>
  );
}

// Pixel trees, one unit a pixel: a round oak, a pine, and a low bush.
const TREES = {
  oak: {
    w: 13,
    h: 15,
    top: "M4 0h5v1H4zM2 1h9v1H2zM1 2h11v2H1zM0 4h13v4H0zM1 8h11v1H1zM2 9h9v1H2z",
    leaf: "M4 1h3v1H4zM2 2h4v1H2zM1 3h3v2H1z",
    trunk: "M5 10h3v5H5z",
  },
  pine: {
    w: 9,
    h: 17,
    top: "M4 0h1v2H4zM3 2h3v2H3zM2 4h5v2H2zM3 6h3v1H3zM1 7h7v2H1zM2 9h5v1H2zM0 10h9v3H0z",
    leaf: "M4 2h1v2H4zM3 4h1v2H3zM2 7h2v2H2zM1 10h2v2H1z",
    trunk: "M4 13h1v4H4z",
  },
  bush: {
    w: 10,
    h: 5,
    top: "M2 0h3v1H2zM6 0h2v1H6zM1 1h8v1H1zM0 2h10v3H0z",
    leaf: "M2 1h2v1H2zM1 2h2v1H1z",
    trunk: "",
  },
} as const;

// Where the few trees stand: spread out, never in a row. `wide` ones only show on wider screens.
const GROVE: Array<{ kind: keyof typeof TREES; x: string; wide?: boolean }> = [
  { kind: "oak", x: "5%" },
  { kind: "bush", x: "14%", wide: true },
  { kind: "pine", x: "63%" },
  { kind: "oak", x: "84%", wide: true },
  { kind: "bush", x: "92%", wide: true },
];

/** The ground a page ends on, answering the dawn sky it starts with: a strip of
 *  pixel grass and a few trees, drawn at whole-pixel scale. Decorative. */
export function Ground({ px = 4 }: { px?: number }) {
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  return (
    <div className="ground" aria-hidden="true">
      {GROVE.map((t, i) => {
        const tree = TREES[t.kind];
        return (
          <svg
            key={i}
            className={`tree${t.wide ? " wide" : ""}`}
            style={{ left: t.x }}
            width={tree.w * px}
            height={tree.h * px}
            viewBox={`0 0 ${tree.w} ${tree.h}`}
            shapeRendering="crispEdges"
            focusable="false"
          >
            <path d={tree.top} className="tree-top" />
            <path d={tree.leaf} className="tree-lit" />
            {tree.trunk ? <path d={tree.trunk} className="tree-trunk" /> : null}
          </svg>
        );
      })}
      <svg
        className="grass"
        width="100%"
        height={4 * px}
        shapeRendering="crispEdges"
        focusable="false"
      >
        <defs>
          {/* Tufts at uneven spots across a wide tile, so the edge never looks stamped. */}
          <pattern
            id={`${uid}-grass`}
            width={37 * px}
            height={4 * px}
            patternUnits="userSpaceOnUse"
          >
            <path
              transform={`scale(${px})`}
              className="grass-lit"
              d="M2 1h1v1H2zM3 0h1v2H3zM9 1h2v1H9zM15 0h1v2H15zM16 1h1v1H16zM22 1h1v1H22zM27 0h1v2H27zM28 1h1v1H28zM33 1h2v1H33zM0 2h37v1H0z"
            />
            <path transform={`scale(${px})`} className="grass-fill" d="M0 3h37v1H0z" />
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill={`url(#${uid}-grass)`} />
      </svg>
    </div>
  );
}
