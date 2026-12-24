export type LandTake = "meadow" | "green";

export interface LandPlot {
  x: number;
  y: number;
  w: number;
  h: number;
  open?: boolean;
}

export interface LandOptions {
  take: LandTake;
  night: boolean;
  width: number;
  height: number;
  horizon: number;
  soil: number;
  plots: LandPlot[];
}

export function landPitch(width: number): number {
  return width < 1100 ? 2 : 3;
}

type Stops = string[];

interface MeadowInk {
  sky: Stops;
  sun: string;
  halo: string;
  cloud: [string, string, string];
  ridge: string;
  stone: string;
  peak: string;
  snow: string;
  ice: string;
  hill: string;
  wall: string;
  wallLit: string;
  wallDark: string;
  roof: string;
  tile: string;
  window: string;
  outline: string;
  bands: Stops;
  lip: string;
  blade: string;
  shade: string;
  pine: [string, string, string, string];
  bloom: Stops;
  rock: [string, string];
  soil: Stops;
  pebble: [string, string];
  root: string;
  gem: Stops;
}

const MEADOW_DAY: MeadowInk = {
  sky: ["#fff6d8", "#ffefc4", "#ffe6b0", "#ffdaa0", "#ffcb92", "#ffb987"],
  sun: "#fffbe6",
  halo: "#fff7c41f",
  cloud: ["#fffdf4", "#ffeed2", "#ffd9b4"],
  ridge: "#d9a9b4",
  stone: "#a8799b",
  peak: "#c493ae",
  snow: "#fffaf0",
  ice: "#f6d9d4",
  hill: "#8fbf5e",
  wall: "#c9c3cf",
  wallLit: "#fff4d6",
  wallDark: "#7d6f8c",
  roof: "#6a2b45",
  tile: "#c7403d",
  window: "#ffd95e",
  outline: "#2b1830",
  bands: ["#a5d85a", "#93cf50", "#82c548", "#72ba41", "#63ad3b", "#57a136"],
  lip: "#c9ee72",
  blade: "#3f8a2c",
  shade: "#33762a",
  pine: ["#3a2a1c", "#1f5a32", "#2f7c3a", "#58a843"],
  bloom: ["#fff6c2", "#ffd23e", "#ff8b3d", "#ff6f91", "#ffffff"],
  rock: ["#b9b0a2", "#7f7669"],
  soil: ["#7b4b2a", "#6b3f22", "#5a341c", "#4a2a17"],
  pebble: ["#a98563", "#8a6a4d"],
  root: "#8f5d36",
  gem: ["#ffd23e", "#ff8b3d", "#fff3b0"],
};

const MEADOW_NIGHT: MeadowInk = {
  sky: ["#150c26", "#1e1033", "#2d163f", "#42194c", "#5e2357", "#873259"],
  sun: "#fff1c4",
  halo: "#ffe8b012",
  cloud: ["#5a3a6e", "#44285a", "#331d48"],
  ridge: "#3b1d47",
  stone: "#2a1638",
  peak: "#43245a",
  snow: "#d9c4ee",
  ice: "#9c7fc4",
  hill: "#1f5a3a",
  wall: "#4d4668",
  wallLit: "#8f86b3",
  wallDark: "#241d3a",
  roof: "#2a1433",
  tile: "#8f2d4f",
  window: "#ffc23c",
  outline: "#0b0614",
  bands: ["#2c7a48", "#276f42", "#22643c", "#1d5936", "#184e30", "#14442a"],
  lip: "#3c9c58",
  blade: "#0f3320",
  shade: "#0c2a1b",
  pine: ["#120b10", "#0a2a1c", "#104028", "#1f6a3c"],
  bloom: ["#fff1a8", "#ffc23c", "#ff8552", "#e07ab0", "#f4ecff"],
  rock: ["#5c5868", "#35323f"],
  soil: ["#3a2418", "#301c13", "#26160f", "#1c100b"],
  pebble: ["#5e4a3c", "#46362b"],
  root: "#4f3422",
  gem: ["#ffc23c", "#ff8552", "#ffe9a0"],
};

interface GreenInk {
  tiles: [string, string];
  fleck: [string, string];
  canopy: [string, string, string, string];
  under: string;
  path: [string, string, string];
  bloom: Stops;
  rock: [string, string, string];
  stump: [string, string];
  cast: string;
  shade: string;
}

const GREEN_DAY: GreenInk = {
  tiles: ["#8fd250", "#86ca49"],
  fleck: ["#a9e063", "#6fb53c"],
  canopy: ["#1f5a2c", "#2f7c35", "#49a140", "#7cc955"],
  under: "#5fa637",
  path: ["#e2c48a", "#cfae72", "#b3905a"],
  bloom: ["#fff6c2", "#ffd23e", "#ff8b3d", "#ff6f91", "#ffffff"],
  rock: ["#c7c0b4", "#948b7e", "#5f9a38"],
  stump: ["#a8713f", "#6f4525"],
  cast: "#3f8a2c66",
  shade: "#0f3a1cb8",
};

const GREEN_NIGHT: GreenInk = {
  tiles: ["#22603a", "#1f5935"],
  fleck: ["#2f7a48", "#184a2c"],
  canopy: ["#061a12", "#0c2e1e", "#15472b", "#24683a"],
  under: "#164428",
  path: ["#6b5638", "#5a472d", "#463722"],
  bloom: ["#fff1a8", "#ffc23c", "#ff8552", "#e07ab0", "#f4ecff"],
  rock: ["#6b6878", "#3f3d4a", "#184a2c"],
  stump: ["#5a3b22", "#392414"],
  cast: "#0b261888",
  shade: "#03100ab8",
};

export function paintLand(canvas: HTMLCanvasElement, options: LandOptions): void {
  const pitch = landPitch(options.width);
  const W = Math.max(1, Math.round(options.width / pitch));
  const H = Math.max(1, Math.round(options.height / pitch));
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.imageSmoothingEnabled = false;

  const R = Math.round;
  const { min, max, sin, cos, abs } = Math;
  let seed = 2411;
  const rand = (n: number) =>
    Math.floor(n * ((seed = (seed * 16807) % 2147483647) / 2147483647));
  const pick = <T>(list: readonly T[]) => list[rand(list.length)] as T;
  const rect = (x: number, y: number, w: number, h: number, c: string) => {
    if (w <= 0 || h <= 0) return;
    ctx.fillStyle = c;
    ctx.fillRect(R(x), R(y), R(w), R(h));
  };
  const dot = (x: number, y: number, c: string) => rect(x, y, 1, 1, c);
  const disk = (x: number, y: number, r: number, c: string) => {
    for (let k = -r; k <= r; k++) {
      const a = R(Math.sqrt(r * r - k * k));
      rect(x - a, y + k, 2 * a + 1, 1, c);
    }
  };
  const plots = options.plots.map((plot) => ({
    x: R(plot.x / pitch),
    y: R(plot.y / pitch),
    w: R(plot.w / pitch),
    h: R(plot.h / pitch),
    open: plot.open === true,
  }));
  const covered = (x: number, y: number, pad = 0) =>
    plots.some(
      (p) =>
        x >= p.x - pad && x <= p.x + p.w + pad && y >= p.y - pad && y <= p.y + p.h + pad,
    );
  const free = (x0: number, y0: number, x1: number, y1: number) =>
    !plots.some((p) => x0 < p.x + p.w && x1 > p.x && y0 < p.y + p.h && y1 > p.y);
  const soil = max(8, min(H, R(options.soil / pitch)));

  if (options.take === "green") green();
  else meadow();

  function meadow() {
    const ink = options.night ? MEADOW_NIGHT : MEADOW_DAY;
    const phone = options.width < 720;
    const hz = max(24, min(soil - 12, R(options.horizon / pitch)));
    const U = W / 2;

    const bands = ink.sky.length;
    for (let i = 0; i < bands; i++) {
      const top = R((hz * i) / bands);
      const bottom = R((hz * (i + 1)) / bands);
      rect(0, top, W, bottom - top + 1, ink.sky[i] as string);
      if (i > 0)
        for (let x = (i % 2) * 2; x < W; x += 4)
          rect(x, top - 1, 2, 1, ink.sky[i] as string);
    }
    const sx = R(W * (phone ? 0.84 : 0.79));
    const sy = R(hz * (phone ? 0.3 : 0.44));
    const sr = R(min(W * 0.06, hz * 0.13));
    for (let i = 3; i >= 1; i--) disk(sx, sy, sr + R(i * sr * 0.5), ink.halo);
    disk(sx, sy, sr, ink.sun);
    if (options.night) {
      disk(sx - R(sr * 0.35), sy - R(sr * 0.3), R(sr * 0.2), "#f2d79a");
      disk(sx + R(sr * 0.3), sy + R(sr * 0.25), R(sr * 0.24), "#f2d79a");
      disk(sx - R(sr * 0.1), sy + R(sr * 0.5), R(sr * 0.12), "#f2d79a");
    }
    cloud(-6, R(hz * 0.5), R(W * 0.2), 9, ink);
    cloud(sx - R(sr * 1.5), sy + R(sr * 0.9), R(sr * 2.6), 5, ink);
    if (!phone) {
      cloud(R(W * 0.2), R(hz * 0.32), R(W * 0.1), 6, ink);
      cloud(R(W * 0.87), R(hz * 0.27), R(W * 0.15), 9, ink);
      cloud(R(W * 0.62), R(hz * 0.16), R(W * 0.06), 4, ink);
    }

    ridgeLine(hz - R(hz * 0.2), 5, ink.ridge, 3, hz);
    for (const [xp, hp] of phone
      ? [
          [0.02, 0.4],
          [0.26, 0.24],
          [0.86, 0.3],
          [1, 0.36],
        ]
      : [
          [0, 0.5],
          [0.09, 0.4],
          [0.24, 0.46],
          [0.33, 0.22],
          [0.63, 0.23],
          [0.74, 0.36],
          [0.87, 0.52],
          [1, 0.42],
        ]) {
      const x = R(W * (xp as number));
      for (const part of [1, 0.7, 0.45]) {
        const h = R(hz * (hp as number) * part);
        const behind = plots.some((p) => {
          const row = min(p.y + p.h, hz) - (hz - h);
          const half = 1.3 * 0.95 * row + 3;
          return p.open && p.y < hz && row > 0 && x - half < p.x + p.w && x + half > p.x;
        });
        if (behind) continue;
        mountain(x, hz - h, R(h * 0.95), h + 4, ink, U);
        break;
      }
    }
    ridgeLine(hz - 8, 4, ink.hill, 1, hz + 2);

    const lift = phone ? 7 : 12;
    const ax = (phone ? [0.2, 0.5, 0.8] : [0.15, 0.5, 0.4, 0.6])
      .map((at) => R(W * at))
      .find((x) => free(x - 24, hz - lift - (phone ? 44 : 60), x + 24, hz - 2));
    if (ax !== undefined) {
      knoll(ax, hz - lift, R(W * (phone ? 0.2 : 0.17)), hz + 6, ink);
      keep(ax, hz - lift + 1, !phone, ink);
      if (!phone)
        for (let j = 0; j < 8; j++)
          pine(ax + 26 + 4 * j, hz - lift + 6 + R(j * 1.1), 9 + rand(8), ink.pine, U);
    }
    const bx = (phone ? [0.91] : [0.88, 0.72])
      .map((at) => R(W * at))
      .find((x) => x !== ax && free(x - 16, hz - 50, x + 16, hz - 2));
    if (bx !== undefined) {
      knoll(bx, hz - (phone ? 4 : 9), R(W * (phone ? 0.14 : 0.13)), hz + 6, ink);
      if (phone) {
        pine(bx - 4, hz - 3, 12, ink.pine, U);
        pine(bx + 4, hz - 3, 17, ink.pine, U);
      } else {
        tower(bx, hz - 8, 12, 22, true, true, ink);
        tower(bx - 10, hz - 8, 8, 11, false, false, ink);
        for (let j = 0; j < 5; j++)
          pine(bx - 24 - 4 * j, hz - 3 + j, 8 + rand(8), ink.pine, U);
      }
    }

    const span = max(1, soil - hz);
    const count = max(ink.bands.length, R(span / 70));
    for (let i = 0; i < count; i++) {
      const top = hz + R((span * i) / count);
      const color = ink.bands[min(ink.bands.length - 1, i)] as string;
      const amp = 3 + (i % 3);
      const phase = i * 1.7;
      const wave = 23 + ((i * 7) % 17);
      for (let x = 0; x < W; x += 2) {
        const y = top + R(amp * sin(x / wave + phase) + 0.4 * amp * cos(x / 9 + phase));
        rect(x, y, 2, soil - y + 2, color);
        if (i > 0) rect(x, y, 2, 1, ink.lip);
      }
    }
    const things = R((W * span) / 150);
    for (let i = 0; i < things; i++) {
      const x = rand(W);
      const y = hz + 6 + rand(max(1, span - 10));
      if (covered(x, y, 1)) continue;
      const kind = rand(10);
      if (kind < 6) blade(x, y, ink);
      else if (kind < 9) flower(x, y, pick(ink.bloom), ink.blade);
      else rock(x, y, ink.rock);
    }
    const edge = phone ? 0 : max(0, R(W * 0.5 - 600 / pitch) - 6);
    if (edge > 10) {
      const trees = R(span / 26);
      for (let i = 0; i < trees; i++) {
        const y = hz + 26 + R((span - 34) * (i / max(1, trees - 1)));
        for (const side of [0, 1]) {
          const x = side ? W - 4 - rand(edge - 6) : 4 + rand(edge - 6);
          if (covered(x, y, 6)) continue;
          if (rand(4) === 0) bush(x, y, ink);
          else pine(x, y, 13 + rand(12), ink.pine, U);
        }
      }
    }
    for (const p of plots) {
      const foot = p.y + p.h;
      if (p.open || foot < hz || foot > soil - 2) continue;
      for (let x = p.x - 2; x < p.x + p.w + 2; x += 2) {
        if (rand(3) === 0) continue;
        rect(x, foot + 1, 1, 2 + rand(2), ink.shade);
      }
    }
    ground(soil, ink);
  }

  function cloud(x: number, y: number, w: number, h: number, ink: MeadowInk) {
    const [top, middle, base] = ink.cloud;
    const orbs = [
      [0.15, 0.45, 0.12],
      [0.31, 0.64, 0.19],
      [0.5, 1, 0.2],
      [0.67, 0.54, 0.15],
      [0.86, 0.32, 0.1],
    ];
    for (let j = 0; j < w; j += 2) {
      let plume = 0;
      for (const [at, r, b] of orbs) {
        const f = (j / w - (at as number)) / (b as number);
        if (abs(f) < 1) plume = max(plume, (r as number) * Math.sqrt(1 - f * f));
      }
      const z = R((plume * h) / 2) * 2;
      if (!z) continue;
      rect(x + j, y - z, 2, z, top);
      rect(
        x + j,
        y - min(z, max(1, R(z * 0.55))),
        2,
        min(z, max(1, R(z * 0.55))),
        middle,
      );
      if (z > 3) rect(x + j, y - 2, 2, 2, base);
    }
    rect(x - 3, y, w + 5, 1, base);
  }

  function ridgeLine(y: number, amp: number, c: string, phase: number, bottom: number) {
    let rough = 0;
    for (let x = 0; x < W; x += 2) {
      rough = max(-3, min(3, rough + rand(3) - 1));
      const z = R(
        y + amp * (sin(x / 31 + phase) + 0.38 * cos(x / 13) + 0.18 * sin(x / 6)) + rough,
      );
      rect(x, z, 2, bottom - z, c);
    }
  }

  function mountain(
    x: number,
    y: number,
    w: number,
    h: number,
    ink: MeadowInk,
    U: number,
  ) {
    let cut = 0;
    let left = x - 1;
    let right = x + 1;
    for (let j = 0; j < h; j++) {
      const r = j / h;
      left -= rand(3);
      right += rand(3);
      left = R(max(x - w * r * 1.22 - 2, min(left, x - w * r * 0.7)));
      right = R(min(x + w * r * 1.26 + 1, max(right, x + w * r * 0.74)));
      cut += rand(3) - 1;
      const spine = R(x + cut * 0.45 + (x > U ? 0.19 : -0.22) * j);
      rect(left, y + j, right - left + 1, 1, ink.stone);
      if (x < U) rect(spine, y + j, right - spine, 1, ink.peak);
      else rect(left, y + j, spine - left, 1, ink.peak);
      for (let k = left; k <= right; k++)
        if (
          j < h * 0.21 ||
          j <
            h *
              (0.29 +
                0.105 * sin((k - x) * 0.52 + j * 0.24) +
                0.064 * sin(k * 0.83 - j * 0.55))
        )
          dot(k, y + j, k >= spine === x < U ? ink.snow : ink.ice);
    }
  }

  function knoll(x: number, top: number, half: number, bottom: number, ink: MeadowInk) {
    for (let u = -half; u <= half; u += 2) {
      const f = u / half;
      const y = top + R((bottom - top) * f * f) + (rand(2) ? 0 : 1);
      rect(x + u, y, 2, bottom - y, ink.bands[1] as string);
      rect(x + u, y, 2, 1, ink.lip);
      if (rand(7) === 0) rect(x + u, y - 1, 1, 1, ink.lip);
    }
  }

  function pine(
    x: number,
    y: number,
    h: number,
    pal: [string, string, string, string],
    U: number,
  ) {
    const [base, dk, mid, lit] = pal;
    rect(x - 1, y - h + 2, h > 22 ? 3 : 1, h, base);
    for (let a = 3; a >= 0; a--) {
      const k = R(h * (0.19 + a * 0.055));
      const bottom = R(y - h * (0.79 - 0.21 * a));
      for (let j = 0; j <= k; j++) {
        const w = R((j / k) ** 1.5 * k * 0.76);
        rect(x - w, bottom - k + j, 2 * w + 1, 1, dk);
        if (j < k - 1) {
          rect(x - R(0.64 * w), bottom - k + j, w, 1, mid);
          rect(
            x < U ? x + R(0.52 * w) : x - w,
            bottom - k + j,
            max(1, R(0.38 * w)),
            1,
            lit,
          );
        }
      }
    }
  }

  function bush(x: number, y: number, ink: MeadowInk) {
    const [, dk, mid, lit] = ink.pine;
    disk(x, y - 3, 4, dk);
    disk(x - 4, y - 2, 3, dk);
    disk(x + 4, y - 2, 3, dk);
    disk(x, y - 4, 3, mid);
    disk(x - 4, y - 3, 2, mid);
    disk(x + 4, y - 3, 2, mid);
    rect(x - 1, y - 6, 2, 1, lit);
    rect(x - 5, y - 4, 2, 1, lit);
    if (rand(2)) dot(x + 2, y - 3, pick(ink.bloom));
  }

  function flag(x: number, y: number, scale: number, ink: MeadowInk) {
    const l = R(12 * scale);
    rect(x, y - l, 1, l, ink.outline);
    dot(x, y - l - 1, ink.window);
    for (let j = 0; j < l; j++) {
      const d = R(1.2 * sin(j * 0.42 - 1));
      rect(x + 1 + j, y - l + d, 1, j >= l - 3 ? 2 : 4, "#e93d27");
      dot(x + 1 + j, y - l + d, "#ff9242");
    }
  }

  function tower(
    x: number,
    y: number,
    w: number,
    h: number,
    spire: boolean,
    standard: boolean,
    ink: MeadowInk,
  ) {
    const l = x - R(w / 2);
    const t = y - h;
    rect(l - 1, t, w + 2, h, ink.outline);
    rect(l, t, w, h, ink.wall);
    rect(l, t, 2, h, ink.wallDark);
    rect(l + R(w * 0.62), t, R(w * 0.38), h, ink.wallLit);
    rect(l + w - 1, t, 1, h, ink.wall);
    for (let j = 0; j < 2; j++)
      for (let k = 0; k < (w >= 11 ? 2 : 1); k++) {
        if (h < 11 && j) continue;
        const z = l + (w >= 11 ? 3 + k * (w - 6) : R(w / 2));
        const u = t + 3 + j * 8;
        rect(z - 1, u, 3, 4, ink.outline);
        dot(z, u - 1, ink.outline);
        rect(z, u, 1, 3, ink.window);
      }
    rect(l - 2, t - 1, w + 4, 2, ink.outline);
    rect(l - 2, t - 2, w + 4, 1, ink.wallLit);
    if (spire) {
      const a = R(w * 0.9);
      for (let j = 0; j <= a; j++) {
        const v = R((j / a) * (w / 2 + 1));
        rect(x - v, t - a - 2 + j, 2 * v + 1, 1, ink.roof);
        rect(x, t - a - 2 + j, v, 1, ink.tile);
        if (v > 1) dot(x + v - 1, t - a - 2 + j, "#ff8f49");
      }
      if (standard) flag(x, t - a - 2, w < 10 ? 0.68 : 1, ink);
      else rect(x, t - a - 4, 1, 3, ink.window);
    } else
      for (let k = l - 2; k < l + w + 2; k += 4) {
        rect(k, t - 5, 2, 3, ink.wall);
        rect(k, t - 5, 2, 1, ink.wallLit);
      }
  }

  function keep(x: number, y: number, big: boolean, ink: MeadowInk) {
    const m = big ? 1 : 0.74;
    const T = (
      dx: number,
      dy: number,
      w: number,
      h: number,
      spire: boolean,
      standard: boolean,
    ) => tower(x + R(m * dx), y + R(m * dy), R(w * m), R(h * m), spire, standard, ink);
    T(-10, -1, 9, 25, true, false);
    T(10, 0, 10, 27, true, false);
    T(0, -1, 13, 36, true, true);
    T(2, 0, 15, 16, false, false);
    T(-15, 0, 8, 13, false, false);
    T(15, 0, 8, 15, false, false);
    rect(x - 2, y - 6, 5, 7, ink.outline);
    rect(x - 1, y - 7, 3, 2, ink.outline);
    rect(x - 1, y - 5, 1, 5, ink.window);
  }

  function blade(x: number, y: number, ink: MeadowInk) {
    rect(x, y - 2, 1, 3, ink.blade);
    rect(x + 2, y - 1, 1, 2, ink.blade);
    if (rand(2)) rect(x - 2, y - 1, 1, 2, ink.lip);
  }

  function flower(x: number, y: number, c: string, stem: string) {
    rect(x, y - 2, 1, 3, stem);
    rect(x - 1, y - 4, 3, 2, c);
    dot(x, y - 5, c);
  }

  function rock(x: number, y: number, pal: readonly string[]) {
    rect(x - 2, y - 2, 5, 3, pal[1] as string);
    rect(x - 1, y - 3, 3, 1, pal[1] as string);
    rect(x - 1, y - 2, 2, 1, pal[0] as string);
  }

  function ground(top: number, ink: MeadowInk) {
    const depth = H - top;
    if (depth <= 0) return;
    for (let i = 0; i < ink.soil.length; i++) {
      const y = top + R((depth * i) / ink.soil.length);
      rect(0, y, W, H - y, ink.soil[i] as string);
      if (i > 0)
        for (let x = (i % 2) * 3; x < W; x += 6)
          rect(x, y - 1, 3, 1, ink.soil[i] as string);
    }
    for (let x = 0; x < W; x += 2) {
      const drop = 2 + rand(3);
      rect(x, top - 1, 2, drop + 1, ink.bands[ink.bands.length - 1] as string);
      rect(x, top - 1, 2, 1, ink.lip);
      if (rand(3) === 0) rect(x, top - 3 - rand(2), 1, 3, ink.blade);
    }
    const bits = R((W * depth) / 110);
    for (let i = 0; i < bits; i++) {
      const x = rand(W);
      const y = top + 7 + rand(max(1, depth - 9));
      const kind = rand(12);
      if (covered(x, y, 4)) continue;
      if (kind < 7) {
        const w = 2 + rand(4);
        rect(x, y, w, 2, ink.pebble[1]);
        rect(x, y, w - 1, 1, ink.pebble[0]);
      } else if (kind < 10) {
        for (let j = 0; j < 5 + rand(6); j++)
          dot(x + j, y + R(sin(j * 0.9) * 1.5), ink.root);
      } else if (kind < 11) {
        rect(x, y, 3, 3, ink.gem[1] as string);
        rect(x, y, 2, 2, ink.gem[0] as string);
        dot(x, y, ink.gem[2] as string);
      } else {
        rect(x, y, 6, 1, ink.pebble[0]);
        rect(x - 1, y - 1, 2, 3, ink.pebble[0]);
        rect(x + 5, y - 1, 2, 3, ink.pebble[0]);
      }
    }
  }

  function green() {
    const ink = options.night ? GREEN_NIGHT : GREEN_DAY;
    const phone = options.width < 720;
    const tile = phone ? 12 : 16;
    for (let y = 0; y < H; y += tile)
      for (let x = 0; x < W; x += tile)
        rect(x, y, tile, tile, ink.tiles[(x / tile + y / tile) % 2 ? 1 : 0]);
    const flecks = R((W * H) / 60);
    for (let i = 0; i < flecks; i++) {
      const x = rand(W);
      const y = rand(H);
      if (rand(2)) rect(x, y, 1, 2, ink.fleck[1]);
      else rect(x, y, 2, 1, ink.fleck[0]);
    }

    const mid = W / 2;
    const sway = phone ? 10 : 34;
    const half = phone ? 5 : 8;
    const centre = (y: number) => mid + sway * sin(y / 46) + 0.4 * sway * sin(y / 17 + 2);
    for (let y = 0; y < H; y++) {
      const c = R(centre(y));
      const w = half + (rand(3) ? 0 : 1);
      rect(c - w - 1, y, 2 * w + 2, 1, ink.path[2]);
      rect(c - w, y, 2 * w, 1, ink.path[1]);
      rect(c - w + 2, y, 2 * w - 5, 1, ink.path[0]);
      if (rand(9) === 0) rect(c - w + 1 + rand(2 * w - 2), y, 2, 1, ink.path[2]);
    }

    const things = R((W * H) / 420);
    for (let i = 0; i < things; i++) {
      const x = rand(W);
      const y = rand(H);
      if (covered(x, y, 3) || abs(x - centre(y)) < half + 4) continue;
      const kind = rand(12);
      if (kind < 7) {
        const c = pick(ink.bloom);
        for (let j = 0; j < 2 + rand(3); j++) {
          const fx = x + rand(9) - 4;
          const fy = y + rand(7) - 3;
          rect(fx - 1, fy, 3, 1, c);
          rect(fx, fy - 1, 1, 3, c);
          dot(fx, fy, "#ffb21f");
        }
      } else if (kind < 9) {
        disk(x + 1, y + 1, 3, ink.cast);
        disk(x, y, 3, ink.rock[1]);
        disk(x - 1, y - 1, 2, ink.rock[0]);
      } else if (kind < 10) {
        disk(x + 1, y + 1, 3, ink.cast);
        disk(x, y, 3, ink.stump[1]);
        disk(x, y, 2, ink.stump[0]);
        dot(x, y, ink.stump[1]);
      } else tree(x, y, 5 + rand(3), ink);
    }

    const side = phone ? 5 : max(8, R(W * 0.5 - 652 / pitch));
    const cap = R((phone ? 64 : 76) / pitch);
    const foot = max(cap, H - soil);
    const spots: Array<[number, number, number]> = [];
    const grove = (x0: number, y0: number, w: number, h: number, gap: number) => {
      for (let y = y0; y < y0 + h; y += gap)
        for (let x = x0; x < x0 + w; x += gap)
          spots.push([
            x + rand(gap) - gap / 2,
            y + rand(gap) - gap / 2,
            (phone ? 5 : 7) + rand(4),
          ]);
    };
    const gap = phone ? 8 : 11;
    grove(-4, -4, W + 8, cap, gap);
    grove(-4, H - foot + 4, W + 8, foot, gap);
    grove(-4, cap - 4, side, H - cap - foot + 8, gap);
    grove(W - side + 4, cap - 4, side, H - cap - foot + 8, gap);
    spots.sort((a, b) => a[1] - b[1]);
    for (const [x, y, r] of spots) if (!covered(x, y, r - 2)) tree(x, y, r, ink);

    const bar = R((phone ? 58 : 70) / pitch);
    rect(0, 0, W, bar, ink.shade);
    for (let j = 0; j < 4; j++)
      for (let x = (j % 2) * 2; x < W; x += 2 + j) rect(x, bar + j, 1, 1, ink.shade);
  }

  function tree(x: number, y: number, r: number, ink: GreenInk) {
    const [edge, dark, mid, lit] = ink.canopy;
    disk(x + 2, y + 3, r, ink.cast);
    disk(x, y, r, edge);
    disk(x, y, r - 1, dark);
    disk(x - 1, y - 1, r - 2, mid);
    disk(x - R(r * 0.35), y - R(r * 0.4), max(1, R(r * 0.42)), lit);
    if (r > 6) dot(x + R(r * 0.3), y + R(r * 0.2), mid);
  }
}
