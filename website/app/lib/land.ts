export interface LandPlot {
  x: number;
  y: number;
  w: number;
  h: number;
  open?: boolean;
}

export interface LandOptions {
  night: boolean;
  width: number;
  height: number;
  horizon: number;
  soil: number;
  sun: number | null;
  sunLift?: number;
  clearSun?: boolean;
  plots: LandPlot[];
}

export function landPitch(width: number): number {
  return width < 1100 ? 2 : 3;
}

type Stops = string[];

interface LandInk {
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
  pine: [string, string, string, string];
  bloom: Stops;
  rock: [string, string];
  soil: Stops;
  pebble: [string, string];
  root: string;
  gem: Stops;
}

const DAY: LandInk = {
  sky: ["#f5894f", "#f99a55", "#fdae5e", "#ffc46d", "#ffd985", "#ffeaa6"],
  sun: "#fff5c8",
  halo: "#fff3b426",
  cloud: ["#ffdcae", "#ffb78c", "#f0917c"],
  ridge: "#c0707c",
  stone: "#5a2a4d",
  peak: "#7c3d5f",
  snow: "#ffdcb4",
  ice: "#f2a890",
  hill: "#86b34a",
  wall: "#c9c3cf",
  wallLit: "#fff4d6",
  wallDark: "#7d6f8c",
  roof: "#6a2b45",
  tile: "#c7403d",
  window: "#ffd95e",
  outline: "#2b1830",
  bands: ["#b0d250", "#9dc748", "#8bbc41", "#79b03b", "#69a336", "#5b9732"],
  lip: "#dcee70",
  blade: "#3f8a2c",
  pine: ["#3a2a1c", "#1f5a32", "#2f7c3a", "#58a843"],
  bloom: ["#fff6c2", "#ffd23e", "#ff8b3d", "#ff6f91", "#ffffff"],
  rock: ["#b9b0a2", "#7f7669"],
  soil: ["#7b4b2a", "#6b3f22", "#5a341c", "#4a2a17"],
  pebble: ["#a98563", "#8a6a4d"],
  root: "#8f5d36",
  gem: ["#ffd23e", "#ff8b3d", "#fff3b0"],
};

const NIGHT: LandInk = {
  sky: ["#170a12", "#22101a", "#331520", "#4c1c22", "#6e2a22", "#96421f"],
  sun: "#ffa24a",
  halo: "#ff8a2a12",
  cloud: ["#5a2a3a", "#44202f", "#331724"],
  ridge: "#3a1826",
  stone: "#1c0c18",
  peak: "#2e1426",
  snow: "#b9837a",
  ice: "#7a4a55",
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
  pine: ["#120b10", "#0a2a1c", "#104028", "#1f6a3c"],
  bloom: ["#fff1a8", "#ffc23c", "#ff8552", "#e07ab0", "#f4ecff"],
  rock: ["#5c5868", "#35323f"],
  soil: ["#3a2418", "#301c13", "#26160f", "#1c100b"],
  pebble: ["#5e4a3c", "#46362b"],
  root: "#4f3422",
  gem: ["#ffc23c", "#ff8552", "#ffe9a0"],
};

export function skyTop(night: boolean): string {
  return (night ? NIGHT : DAY).sky[0];
}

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
  const ink = options.night ? NIGHT : DAY;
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
  const sr = R(min(W * (phone ? 0.3 : 0.115), hz * 0.62));
  const sx = options.sun !== null ? R(options.sun / pitch) : R(W * (phone ? 0.84 : 0.79));
  const bank = hz - R(sr * 0.3);
  const sy = bank - R((options.sunLift ?? 0) / pitch);
  for (let i = 3; i >= 1; i--) disk(sx, sy, sr + R(i * sr * 0.5), ink.halo);
  disk(sx, sy, sr, ink.sun);
  if (!options.clearSun) {
    cloud(sx - R(sr * 1.7), bank - R(sr * 0.72), R(sr * 1.5), 3);
    cloud(sx + R(sr * 0.5), bank - R(sr * 0.52), R(sr * 1.3), 3);
  }
  if (!phone) {
    for (const [dx, dy] of [
      [-1.5, -0.9],
      [-1.25, -1.05],
      [1.3, -1.2],
      [1.6, -1.0],
      [1.45, -0.8],
    ]) {
      const x = sx + R((dx as number) * sr);
      const y = bank + R((dy as number) * sr);
      rect(x - 2, y, 2, 1, ink.outline);
      rect(x + 1, y, 2, 1, ink.outline);
      dot(x, y + 1, ink.outline);
    }
    cloud(R(W * 0.2), R(hz * 0.32), R(W * 0.1), 6);
    cloud(R(W * 0.87), R(hz * 0.27), R(W * 0.15), 9);
    cloud(R(W * 0.62), R(hz * 0.16), R(W * 0.06), 4);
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
      const h = R(hz * (hp as number) * part * 0.8);
      const behindWords = plots.some((p) => {
        const row = min(p.y + p.h, hz) - (hz - h);
        const half = 1.3 * 0.95 * row + 3;
        return p.open && p.y < hz && row > 0 && x - half < p.x + p.w && x + half > p.x;
      });
      if (behindWords) continue;
      mountain(x, hz - h, R(h * 0.95), h + 4);
      break;
    }
  }
  ridgeLine(hz - 8, 4, ink.hill, 1, hz + 8);

  const lift = phone ? 7 : 12;
  const small = phone || hz < 96;
  const size = small ? 0.74 : 1;
  const reach = small ? 44 : 60;
  const ax = (phone ? [0.2, 0.5, 0.8, 0.86] : [0.15, 0.5, 0.4, 0.6, 0.76, 0.9])
    .map((at) => R(W * at))
    .find((x) => free(x - 24, hz - lift - reach, x + 24, hz - 2));
  if (ax !== undefined) {
    knoll(ax, hz - lift, R(W * (phone ? 0.2 : 0.17)), hz + 6);
    keep(ax, hz - lift + 1, size);
    if (!phone)
      for (let j = 0; j < 8; j++)
        pine(ax + 26 + 4 * j, hz - lift + 6 + R(j * 1.1), 9 + rand(8));
  }
  const bx = (phone ? [0.91] : [0.88, 0.72, 0.1])
    .map((at) => R(W * at))
    .find(
      (x) =>
        (ax === undefined || abs(x - ax) > 50) && free(x - 16, hz - 50, x + 16, hz - 2),
    );
  if (bx !== undefined) {
    knoll(bx, hz - (phone ? 4 : 9), R(W * (phone ? 0.14 : 0.13)), hz + 6);
    if (phone || hz < 70) {
      pine(bx - 4, hz - 3, 12);
      pine(bx + 4, hz - 3, 17);
    } else {
      tower(bx, hz - 8, 12, 22, true, true);
      tower(bx - 10, hz - 8, 8, 11, false, false);
      for (let j = 0; j < 5; j++) pine(bx - 24 - 4 * j, hz - 3 + j, 8 + rand(8));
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
    if (kind < 6) blade(x, y);
    else if (kind < 9) flower(x, y, pick(ink.bloom));
    else rock(x, y);
  }
  const edge = phone ? 0 : max(0, R(W * 0.5 - 600 / pitch) - 6);
  if (edge > 10) {
    const trees = R(span / 26);
    for (let i = 0; i < trees; i++) {
      const y = hz + 26 + R((span - 34) * (i / max(1, trees - 1)));
      for (const side of [0, 1]) {
        const x = side ? W - 4 - rand(edge - 6) : 4 + rand(edge - 6);
        if (covered(x, y, 6)) continue;
        if (rand(4) === 0) bush(x, y);
        else pine(x, y, 13 + rand(12));
      }
    }
  }
  ground(soil);

  function cloud(x: number, y: number, w: number, h: number) {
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

  function mountain(x: number, y: number, w: number, h: number) {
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

  function knoll(x: number, top: number, half: number, bottom: number) {
    for (let u = -half; u <= half; u += 2) {
      const f = u / half;
      const y = top + R((bottom - top) * f * f) + (rand(2) ? 0 : 1);
      rect(x + u, y, 2, bottom - y, ink.bands[1] as string);
      rect(x + u, y, 2, 1, ink.lip);
      if (rand(7) === 0) rect(x + u, y - 1, 1, 1, ink.lip);
    }
  }

  function pine(x: number, y: number, h: number) {
    const [base, dk, mid, lit] = ink.pine;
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

  function bush(x: number, y: number) {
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

  function flag(x: number, y: number, scale: number) {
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
      if (standard) flag(x, t - a - 2, w < 10 ? 0.68 : 1);
      else rect(x, t - a - 4, 1, 3, ink.window);
    } else
      for (let k = l - 2; k < l + w + 2; k += 4) {
        rect(k, t - 5, 2, 3, ink.wall);
        rect(k, t - 5, 2, 1, ink.wallLit);
      }
  }

  function keep(x: number, y: number, m: number) {
    const T = (
      dx: number,
      dy: number,
      w: number,
      h: number,
      spire: boolean,
      standard: boolean,
    ) => tower(x + R(m * dx), y + R(m * dy), R(w * m), R(h * m), spire, standard);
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

  function blade(x: number, y: number) {
    rect(x, y - 2, 1, 3, ink.blade);
    rect(x + 2, y - 1, 1, 2, ink.blade);
    if (rand(2)) rect(x - 2, y - 1, 1, 2, ink.lip);
  }

  function flower(x: number, y: number, c: string) {
    rect(x, y - 2, 1, 3, ink.blade);
    rect(x - 1, y - 4, 3, 2, c);
    dot(x, y - 5, c);
  }

  function rock(x: number, y: number) {
    rect(x - 2, y - 2, 5, 3, ink.rock[1]);
    rect(x - 1, y - 3, 3, 1, ink.rock[1]);
    rect(x - 1, y - 2, 2, 1, ink.rock[0]);
  }

  function ground(top: number) {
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
}
