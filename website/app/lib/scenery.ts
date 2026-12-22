export interface SceneryLayers {
  view: HTMLElement;
  high: HTMLCanvasElement;
  skyline: HTMLCanvasElement;
  hills: HTMLCanvasElement;
  near: HTMLCanvasElement;
  balloon: HTMLElement | null;
  curb: HTMLCanvasElement | null;
}

export interface SceneryOptions {
  kind: "home" | "banner";
  night: boolean;
  shoreTop?: number;
  clipTop?: number;
  dashboard?: boolean;
}

type Ctx = CanvasRenderingContext2D;

export function paintScenery(layers: SceneryLayers, options: SceneryOptions): void {
  const { view } = layers;
  const vw = view.clientWidth;
  const vh = view.clientHeight;
  if (!vw || !vh) return;
  const { night } = options;
  const phone = vw < 720;
  const small = vw < 560;
  const pitch = vw < 1100 ? 2 : Math.max(3, Math.round(vw / 560));
  const W = Math.round(vw / pitch);
  const H = Math.round(vh / pitch);
  const U = W / 2;
  let seed = 2411;
  let ctx: Ctx | null = null;
  const R = Math.round;
  const { min, max } = Math;
  const rand = (n: number) =>
    Math.floor(n * ((seed = (seed * 16807) % 2147483647) / 2147483647));
  const pick = <T>(list: T[]) => list[rand(list.length)];
  const lerp = (a: number, b: number, f: number) => a + (b - a) * f;
  const layer = (canvas: HTMLCanvasElement, w = W, h = H) => {
    canvas.width = w;
    canvas.height = h;
    ctx = canvas.getContext("2d");
    if (ctx) ctx.imageSmoothingEnabled = false;
  };
  const rect = (
    x: number,
    y: number,
    w: number,
    h: number,
    c: string | CanvasGradient,
  ) => {
    if (!ctx || !c || w <= 0 || h <= 0) return;
    ctx.fillStyle = c;
    ctx.fillRect(R(x), R(y), R(w), R(h));
  };
  const dot = (x: number, y: number, c: string) => rect(x, y, 1, 1, c);
  const alpha = (value: number) => {
    if (ctx) ctx.globalAlpha = value;
  };
  function grad(y: number, h: number, stops: Array<[number, string]>) {
    if (!ctx) return;
    const g = ctx.createLinearGradient(0, y, 0, y + h);
    for (const [stop, c] of stops) g.addColorStop(stop, c);
    rect(0, y, W, h, g);
  }
  function disk(x: number, y: number, r: number, c: string) {
    for (let k = -r; k <= r; k++) {
      const a = R(Math.sqrt(r * r - k * k));
      rect(x - a, y + k, 2 * a + 1, 1, c);
    }
  }
  function stroke(x1: number, y1: number, x2: number, y2: number, c: string) {
    const steps = max(1, Math.abs(x2 - x1), Math.abs(y2 - y1));
    for (let i = 0; i <= steps; i++)
      rect(lerp(x1, x2, i / steps), lerp(y1, y2, i / steps), 1, 1, c);
  }
  const colors = (day: string, dark: string) =>
    (night ? dark : day).split(" ").map((c) => `#${c}`);
  const [
    snow,
    ice,
    peak,
    stone,
    far,
    bank,
    wood,
    deep,
    trunk,
    edge,
    grass,
    leaf,
    fern,
    shadow,
    wall,
    light,
    roof,
    tile,
    windowColor,
  ] = colors(
    "f8fcff c4e1fa 91b8db 6290bc 759fca 477faa 235b82 143652 0a263e 68b850 b8e967 398759 1f6356 104455 bacbdd fff0cf 572d55 c53c43 ffda62",
    "c1d6ff 81a8ff 475fc1 253381 3343a3 162460 0a1539 070d26 030611 127480 41c0a6 155b68 0e384d 08192f 364c85 7991d0 251835 922e53 ffbe39",
  );
  const skyTop = night ? "#030519" : "#67baf0";
  const disc = night ? "#fff1b1" : "#fff7bc";

  function cloud(x: number, y: number, w: number, h: number, which = 0) {
    const [top, middle, base] = colors("fffdf1 d6edfa b4dafa", "414b9d 29347a 16235d");
    alpha(which === 1 ? 0.46 : which === 2 ? 0.68 : 0.92);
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
        const f = (j / w - at) / b;
        if (Math.abs(f) < 1) plume = max(plume, r * Math.sqrt(1 - f * f));
      }
      const z = R((plume * h) / 2) * 2;
      if (z) {
        rect(x + j, y - z, 2, z, top);
        const shade = min(z, max(1, R(z * 0.61 + Math.cos(j * 0.4))));
        rect(x + j, y - shade, 2, shade, middle);
        if (z > 3) rect(x + j, y - 2, 2, 2, base);
      }
    }
    rect(x - 3, y, w + 5, 1, base);
    rect(x + R(w / 5), y + 3, R(w * 0.49), 1, middle);
    rect(x - 5, y + 3, R(w * 0.18), 1, base);
    alpha(1);
  }
  function bird(x: number, y: number, c: string) {
    stroke(x - 2, y - 1, x, y + 1, c);
    stroke(x, y + 1, x + 2, y - 1, c);
    rect(x - 3, y - 1, 1, 1, c);
    rect(x + 2, y - 1, 1, 1, c);
  }
  function ridge(y: number, amp: number, c: string, phase: number) {
    let rough = 0;
    for (let x = 0; x < W; x += 2) {
      rough = max(-3, min(3, rough + rand(3) - 1));
      const z = R(
        y +
          amp *
            (Math.sin(x / 31 + phase) +
              0.38 * Math.cos(x / 13) +
              0.18 * Math.sin(x / 6)) +
          rough,
      );
      rect(x, z, 2, H - z, c);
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
      const brow = j < h * 0.21;
      rect(left, y + j, right - left + 1, 1, stone);
      if (x < U) rect(spine, y + j, right - spine, 1, peak);
      else rect(left, y + j, spine - left, 1, peak);
      const c = R(1 + Math.sin(0.31 * j) + rand(3) + r * 2);
      if (j > h * 0.15 && j < h * 0.72) {
        rect(x < U ? spine + c : spine - c - 3, y + j, 3, 1, stone);
        rect(x < U ? left + R(0.28 * j) : right - R(0.28 * j), y + j, 2, 1, peak);
      }
      for (let k = left; k <= right; k++)
        if (
          brow ||
          j <
            h *
              (0.29 +
                0.105 * Math.sin((k - x) * 0.52 + j * 0.24) +
                0.064 * Math.sin(k * 0.83 - j * 0.55))
        )
          dot(k, y + j, k >= spine === x < U ? snow : ice);
      if (r < 0.47 && r > 0.24) rect(x < U ? right - 2 : left, y + j, 2, 1, snow);
    }
  }
  function pine(x: number, y: number, h: number, pal = [trunk, shadow, fern, leaf]) {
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
  function flag(x: number, y: number, scale = 1) {
    const l = R(12 * scale);
    rect(x, y - l, 1, l, deep);
    dot(x, y - l - 1, windowColor);
    for (let j = 0; j < l; j++) {
      const d = R(1.2 * Math.sin(j * 0.42 - 1));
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
    rect(l - 1, t, w + 2, h, deep);
    rect(l, t, w, h, wall);
    rect(l, t, 2, h, wood);
    rect(l + R(w * 0.62), t, R(w * 0.38), h, light);
    rect(l + w - 1, t, 1, h, wall);
    for (let j = 0; j < max(3, (h * w) / 28); j++)
      rect(l + rand(w - 2), t + rand(h), 2, 1, "#15173947");
    for (let j = 0; j < 2; j++)
      for (let k = 0; k < (w >= 11 ? 2 : 1); k++) {
        if (h < 11 && j) continue;
        const z = l + (w >= 11 ? 3 + k * (w - 6) : R(w / 2));
        const u = t + 3 + j * 8;
        rect(z - 1, u, 3, 4, deep);
        dot(z, u - 1, deep);
        rect(z, u, 1, 3, windowColor);
      }
    rect(l - 2, t - 1, w + 4, 2, deep);
    rect(l - 2, t - 2, w + 4, 1, light);
    if (spire) {
      const a = R(w * 0.9);
      for (let j = 0; j <= a; j++) {
        const v = R((j / a) * (w / 2 + 1));
        rect(x - v, t - a - 2 + j, 2 * v + 1, 1, roof);
        rect(x, t - a - 2 + j, v, 1, tile);
        if (j % 4 === 0) rect(x - v, t - a - 2 + j, 2 * v, 1, "#0b163449");
        if (v > 1) dot(x + v - 1, t - a - 2 + j, "#ff8f49");
      }
      if (standard) flag(x, t - a - 2, w < 10 ? 0.68 : 1);
      else rect(x, t - a - 4, 1, 3, windowColor);
    } else
      for (let k = l - 2; k < l + w + 2; k += 4) {
        rect(k, t - 5, 2, 3, wall);
        rect(k, t - 5, 2, 1, light);
      }
  }
  function keep(x: number, y: number, big: boolean) {
    const m = big ? 1 : 0.74;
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
    rect(x - 2, y - 6, 5, 7, deep);
    rect(x - 1, y - 7, 3, 2, deep);
    rect(x - 1, y - 5, 1, 5, windowColor);
  }
  function cliff(x: number, y: number, width: number, height: number) {
    const end = R(width / 2);
    for (let u = -end; u <= end;) {
      const block = rand(5) + 2;
      const dh = R(height) - rand(5);
      const col = pick([deep, wood, deep, shadow]);
      if (dh > 0) {
        rect(x + u, y, block, dh, deep);
        rect(x + u, y, block - 1, dh - 2, col);
        rect(x + u, y, 1, R(0.5 * dh), fern);
        rect(x + u, y + 3, block - 1, 3, trunk);
      }
      u += block;
    }
    for (let u = -end; u <= end; u += 2) {
      const sy = y + rand(2);
      const n = rand(3);
      rect(x + u, sy, 2, 4 + n, shadow);
      rect(x + u, sy, 2, 2 + rand(2), edge);
      rect(x + u, sy, 2, 1, grass);
      if (rand(12) < 2) rect(x + u, sy - 2, 1, 2, edge);
      if (rand(9) === 0) dot(x + u, sy - 2, pick(["#fff6a1", "#ff855a"]));
    }
  }
  function water(top: number, bottom: number, count: number) {
    grad(
      top,
      bottom - top,
      night
        ? [
            [0, "#4c69bd"],
            [0.42, "#143d76"],
            [1, "#07182e"],
          ]
        : [
            [0, "#a7e6fa"],
            [0.28, "#53bfdc"],
            [1, "#2981a6"],
          ],
    );
    for (let j = 0; j < count; j++)
      rect(
        rand(W),
        top + rand(bottom - top),
        rand(9) + 1,
        1,
        pick(["#fffaea63", "#ffecb653", "#10143841"]),
      );
  }
  function balloonAt(x: string, y: string, w: string, shown: boolean) {
    const b = layers.balloon;
    if (!b) return;
    b.style.setProperty("--bx", x);
    b.style.setProperty("--by", y);
    b.style.setProperty("--bw", w);
    b.style.display = shown ? "block" : "none";
  }
  function curb() {
    if (!layers.curb) return;
    layer(layers.curb, W, 5);
    rect(0, 0, W, 2, deep);
    for (let i = 0; i < W; i += 2) {
      const d = rand(4);
      rect(i, 1, 2, 1 + R(d / 3), trunk);
      if (d === 1) rect(i, 2, 2, 1, wood);
    }
  }

  if (options.kind === "banner") {
    const left = !!options.dashboard && !small;
    const mini = !!options.dashboard && small;
    const plain = vw < 950;
    const h = mini && options.clipTop ? R(options.clipTop / pitch) + 2 : H;
    const shore = R(h * 0.86);
    const ax = R(W * (left ? (vw < 720 ? 0.51 : 0.48) : phone ? 0.105 : 0.178));
    const ay = R(h * 0.86);
    const sunX = R(W * (left ? 0.602 : phone ? 0.857 : 0.732));
    const sunY = R(h * (mini ? 0.49 : left ? 0.39 : 0.34));
    const sunR = R(min(W * 0.065, h * (mini ? 0.086 : phone ? 0.112 : 0.129)));
    layer(layers.high);
    grad(
      0,
      h,
      night
        ? [
            [0, skyTop],
            [0.38, "#0b1240"],
            [0.61, "#1e3389"],
            [0.78, "#8653a0"],
            [1, "#ff9765"],
          ]
        : [
            [0, skyTop],
            [0.37, "#78c5f4"],
            [0.58, "#a0dcf8"],
            [0.81, "#ffe1aa"],
            [1, "#ffb879"],
          ],
    );
    for (let i = 3; i; i--)
      disk(sunX, sunY, sunR + R(i * sunR * 0.57), night ? "#acbbff0c" : "#fff4b520");
    disk(sunX, sunY, sunR, disc);
    if (night) {
      disk(sunX - R(sunR * 0.4), sunY - R(sunR * 0.29), R(sunR * 0.16), "#f9d98c");
      disk(sunX + R(sunR * 0.3), sunY + R(sunR * 0.29), R(sunR * 0.2), "#f9d98c");
      dot(sunX + 1, sunY - 2, "#f4c780");
    } else
      for (let j = R(sunR * 0.36); j < sunR; j += 3)
        rect(sunX - sunR - 1, sunY + j, 2 * sunR + 3, 1, "#ffdc8a");
    const cloudY = R(h * (left ? 0.62 : mini ? 0.66 : 0.49));
    cloud(-8, cloudY, R(W * 0.22), 6, 2);
    cloud(sunX - R(sunR * 0.42), sunY + R(sunR * 0.74), R(sunR * 2.2), 3, 1);
    if (!phone) {
      cloud(R(0.832 * W), R(0.49 * h), R(0.19 * W), 10, 2);
      cloud(R(W * (left ? 0.33 : 0.196)), R(h * 0.38), R(W * 0.1), 6, 1);
      cloud(R(0.95 * W), R(h * 0.28), R(W * 0.06), 4, 1);
    }
    if (!night && !phone) {
      const x = R(W * (left ? 0.59 : 0.649));
      const y = R(h * 0.43);
      bird(x, y, wood);
      bird(x + 10, y - 3, wood);
    }
    balloonAt(left ? "54%" : "29%", left ? "30%" : "9%", "clamp(21px,2vw,36px)", !plain);
    layer(layers.skyline);
    ridge(shore - 6, 3, far, 3);
    const peaks = phone
      ? [
          [0, 0.46],
          [0.21, 0.69],
          [0.39, 0.75],
          [0.69, 0.66],
          [0.79, 0.6],
          [1, 0.44],
        ]
      : [
          [0, 0.41],
          [0.091, 0.52],
          [0.24, 0.6],
          [0.31, 0.56],
          [0.47, 0.7],
          [0.568, 0.68],
          [0.674, 0.52],
          [0.767, 0.63],
          [0.865, 0.45],
          [1, 0.51],
        ];
    for (const [xp, yp] of peaks) {
      const y = R(
        max(yp, mini && xp > 0.16 && xp < 0.84 ? 0.738 : left && xp < 0.38 ? 0.72 : 0) *
          h,
      );
      const d = shore - y + 5;
      mountain(R(W * xp), y, R(d * 1.14), d);
    }
    ridge(shore - 3, 3, bank, 1);
    water(shore, h, W * 0.37);
    layer(layers.hills);
    for (let x = 0; x < W; x += 3) {
      const f = x / W;
      if (f > 0.32 && f < 0.75) continue;
      const y = shore + R(3 * Math.cos(x / 21));
      rect(x, y, 3, shore - y + 4, wood);
      if (rand(3)) pine(x, y, 3 + rand(7), [wood, wood, wood, wood]);
    }
    const tall = ay > 67 || (!phone && ay > 55);
    cliff(ax, ay, tall ? 35 : 27, h - ay + 3);
    if (tall) keep(ax, ay, false);
    else {
      tower(ax, ay, 9, 16, true, true);
      tower(ax - 7, ay, 6, 9, false, false);
    }
    if (!left) {
      const x = R(W * (phone ? 0.912 : 0.819));
      const y = R(h * 0.866);
      if (!phone) {
        cliff(x, y, 32, h - y + 3);
        tower(x, y, 9, 16, true, true);
        tower(x - 7, y, 6, 9, false, false);
      } else {
        cliff(x, y, 25, h - y + 5);
        pine(x - 3, y, 11);
        pine(x + 5, y, 16);
      }
    }
    layer(layers.near);
    for (const side of [-1, 1]) {
      const at = side < 0 ? 0 : W - 1;
      const len = R(W * (phone ? 0.085 : 0.132));
      const base = h - 4;
      cliff(at, base, len * 2, 13);
      for (let j = 0; j < len; j += 3) {
        const x = at - side * j;
        const l = R((1 - j / len) * h * (0.16 + rand(12) * 0.01)) + 4;
        pine(x, base + 2, l, [trunk, trunk, deep, deep]);
      }
    }
    for (let x = 0; x < W; x += 2) {
      const y = h - 2 - R(Math.cos(x / 15)) - rand(2);
      rect(x, y, 2, H - y, deep);
    }
    curb();
    return;
  }

  const shoreAt = R((options.shoreTop ?? vh * 0.8) / pitch);
  const alpine = R(H * (phone ? 0.9 : 0.82));
  const lake = alpine + R(0.04 * H);
  layer(layers.high);
  grad(
    0,
    H,
    night
      ? [
          [0, skyTop],
          [0.24, "#060b2d"],
          [0.51, "#102168"],
          [0.68, "#243f9a"],
          [0.81, "#a85fa4"],
          [0.96, "#ff966d"],
        ]
      : [
          [0, skyTop],
          [0.38, "#78c5f4"],
          [0.61, "#9cdbf7"],
          [0.78, "#ffdd9f"],
          [1, "#ffbb8a"],
        ],
  );
  for (let i = 0; i < W * 0.53; i++) {
    const x = rand(W);
    const y = R(H * 0.6) + rand(R(H * 0.35));
    if (Math.abs(x - U) > min(0.33 * W, 102)) rect(x, y, 4 + rand(24), 1, "#fff5de13");
  }
  const medium = vw >= 720 && vw < 1280;
  const sx = R(W * (phone ? 0.86 : medium ? 0.81 : 0.774));
  const sy = R(H * (phone ? 0.138 : medium ? 0.178 : 0.385));
  const radius = R(min(W * 0.063, H * (small ? 0.059 : medium ? 0.083 : 0.098)));
  for (let i = 3; i >= 1; i--)
    disk(sx, sy, radius + R(i * radius * 0.47), night ? "#acbbff09" : "#fff4b515");
  disk(sx, sy, radius, disc);
  if (night) {
    for (const [dx, dy, r] of [
      [0.32, -0.45, 0.18],
      [0.4, -0.35, 0.15],
      [0.58, -0.09, 0.08],
      [-0.25, 0.55, 0.13],
      [-0.49, 0.39, 0.09],
      [0.09, 0.34, 0.1],
      [-0.51, -0.35, 0.18],
    ])
      disk(sx + R(dx * radius), sy + R(dy * radius), R(radius * r * 0.8), "#f9d98c");
  } else
    for (let j = R(radius * 0.42); j < radius; j += 3)
      rect(sx - radius - 1, sy + j, 2 * radius + 3, 1, "#ffdc8a");
  if (phone) {
    cloud(-9, R(H * 0.21), R(W * 0.27), 9, 2);
    cloud(W - R(W * 0.23), sy + R(radius * 0.83), R(W * 0.25), 8, 2);
    cloud(-12, R(H * 0.065), R(0.157 * W), 6, 1);
  } else {
    cloud(-11, R(H * 0.23), R(W * 0.17), 12, 1);
    cloud(
      R(W * (medium ? 0.095 : 0.215)),
      R(H * 0.302),
      R(W * (medium ? 0.084 : 0.11)),
      10,
      1,
    );
    cloud(sx - R(radius * 1.75), sy + R(radius * 0.75), R(radius * 2.6), 8, 1);
    cloud(R(0.875 * W), R(H * 0.265), R(W * 0.17), 13, 2);
    if (!medium) cloud(R(0.63 * W), R(0.145 * H), R(W * 0.06), 5, 1);
    cloud(R(W * 0.035), R(H * 0.475), R(W * 0.2), 15, 2);
    cloud(R(0.825 * W), R(H * 0.48), R(0.19 * W), 9, 1);
  }
  if (!night) {
    const x = phone ? R(W * 0.13) : medium ? R(W * 0.065) : R(W * 0.247);
    const y = R(H * (phone ? 0.202 : medium ? 0.295 : 0.434));
    bird(x, y, wood);
    bird(x + 10, y - 4, wood);
    if (!phone && !medium) bird(x - 15, y - 7, wood);
  }
  balloonAt(
    phone ? "10%" : "20%",
    phone ? "8%" : "15%",
    phone ? "clamp(24px,6.6vw,37px)" : "clamp(34px,3.2vw,59px)",
    true,
  );
  layer(layers.skyline);
  ridge(alpine - 0.12 * H, 6, far, 3);
  for (const [xp, yp, z] of phone
    ? [
        [0, 0.57, 0.33],
        [0.24, 0.75, 0.16],
        [0.88, 0.68, 0.24],
        [1, 0.57, 0.26],
      ]
    : [
        [0, 0.43, 0.41],
        [0.089, 0.54, 0.34],
        [0.235, 0.53, 0.39],
        [0.32, 0.69, 0.14],
        [0.59, 0.71, 0.25],
        [0.72, 0.59, 0.23],
        [0.867, 0.457, 0.425],
        [1, 0.555, 0.32],
      ]) {
    const ht = R(H * z);
    mountain(R(xp * W), R(yp * H), R(ht * 0.92), ht + 8);
  }
  ridge(alpine - 9, 7, bank, 1);
  water(lake, H, W * 0.62);
  layer(layers.hills);
  const ax = phone ? R(W * 0.101) : R(W * (medium ? 0.126 : 0.159));
  const ay = phone ? shoreAt + 28 : R(H * 0.734);
  const big = !phone && W >= 420;
  const start = ay + 5;
  let n = 0;
  for (let i = 0; i < W; i += 2) {
    const f = i / W;
    let y: number;
    if (f < 0.37) y = start + max(0, i - ax - 18) * 0.45 + Math.sin(i / 12) * 3;
    else if (f > 0.59) y = lake + min(4, (0.69 - f) * H * 0.46) + Math.sin(i / 12) * 4;
    else continue;
    n = max(-3, min(3, n + rand(3) - 1));
    y = R(y + n);
    if (y > lake + 3) continue;
    rect(i, y, 2, lake + 4 - y, wood);
    if (rand(4) !== 1) pine(i, y, 4 + rand(9), [wood, wood, wood, wood]);
  }
  if (big)
    for (let j = 0; j < 3; j++)
      tower(ax - 25 - j * 10, ay + 3, 8, 9 + rand(8), j === 1, false);
  cliff(ax, ay - 1, big ? 48 : 35, lake - ay + 5);
  keep(ax, ay, big);
  if (!phone) {
    for (let j = 0; j < 9; j++)
      pine(ax + 25 + 3 * j, ay + 12 + R(j * 1.2), 9 + rand(9), [deep, deep, deep, wood]);
    const t = R(W * 0.893);
    cliff(t, lake - 15, 40, 22);
    tower(t, lake - 15, 12, 23, true, true);
    tower(t - 10, lake - 15, 8, 11, false, false);
  }
  layer(layers.near);
  for (const side of [-1, 1]) {
    const at = side < 0 ? 0 : W - 1;
    const dist = phone ? 0.116 : 0.154;
    const y = H - R(H * (side < 0 ? 0.112 : 0.135));
    cliff(at, y, R(W * dist * 1.92), H - y + 10);
    for (let i = 0; i < 7; i++) {
      const x = at - side * R(W * dist * (i / 7));
      const h = R((0.15 + (0.14 * rand(10)) / 10) * H * (1 - i / 10));
      pine(x, y, h);
    }
    for (let i = 0; i < 8; i++) {
      const x = at - side * R(W * dist * (i / 6));
      pine(x, H - 1, R(8 + rand(10)), [trunk, trunk, deep, deep]);
    }
  }
  for (let i = 0; i < W; i += 2) {
    const y = H - 2 - R(2 * Math.cos(i / 15)) - rand(2);
    rect(i, y, 2, H - y, deep);
  }
  curb();
}
