import {
  percent,
  signed,
  type Wrapped,
  type WrappedDayState,
  type WrappedStory,
} from "./wrapped";

/** The poster image, 3:4, posts whole on X, Discord and phone stories. */
export const POSTER = { width: 1080, height: 1440 };

export interface PosterFacts {
  name: string;
  clan: string | null;
  tag: string;
  /** "JUL 2026 WRAPPED". */
  badge: string;
  persona: { key: string; name: string; reason: string };
  rank: string;
  trophies: string | null;
  /** "TOP 10% OF PLAYERS", only for the top half. */
  top: string | null;
  /** A few short highlights for the ribbon along the bottom. */
  ribbon: string[];
  /** The 28 Legend days the fingerprint ring draws. */
  days: { state: WrappedDayState; net: number | null; best: boolean; perfect: boolean }[];
}

const counted = (value: number) => value.toLocaleString("en-US");

/** What the poster shows, the same on the page and in the image. */
export function posterFacts(wrapped: Wrapped, story: WrappedStory): PosterFacts {
  const { season, league, armies, persona } = story;
  const middle = new Date(Date.parse(season.seasonStart) + 14 * 86_400_000);
  const month = middle.toLocaleString("en-US", { month: "short", timeZone: "UTC" });
  const beats = league.finalTrophies?.beatsPercent;
  const top = beats == null ? null : Math.max(1, 100 - beats);
  const army = armies?.offense[0];
  const best = season.rhythm.bestDay;
  const perfect = new Set(season.rhythm.perfectDays);
  return {
    name: wrapped.name ?? wrapped.tag,
    clan: wrapped.clan,
    tag: wrapped.tag,
    badge: `${month} ${middle.getUTCFullYear()} Wrapped`.toUpperCase(),
    persona,
    rank: `#${counted(season.officialFinalRank)}`,
    trophies: season.finalTrophies === null ? null : counted(season.finalTrophies),
    top: top !== null && top <= 50 ? `TOP ${top}% OF PLAYERS` : null,
    ribbon: [
      league.offense?.yours == null ? null : `${percent(league.offense.yours)} 3★`,
      league.defense?.yours == null
        ? null
        : `−${league.defense.yours.toFixed(1)} a defense`,
      best && best.netChange > 0 ? `${signed(best.netChange)} best day` : null,
      army ? (army.variant?.name ?? army.name) : null,
    ].filter((item): item is string => item !== null),
    days: season.days.map((day) => ({
      state: day.state,
      net: day.netChange,
      best: best?.day === day.day,
      perfect: perfect.has(day.day),
    })),
  };
}

/** One sentence for people who cannot see the image. */
export function posterDescription(facts: PosterFacts): string {
  return [
    `Season Wrapped poster for ${facts.name}: ${facts.persona.name}.`,
    ` Official final rank ${facts.rank}`,
    facts.trophies ? ` on ${facts.trophies} trophies.` : ".",
    facts.top ? ` ${facts.top.toLowerCase().replace("top", "Top")}.` : "",
    facts.ribbon.length ? ` ${facts.ribbon.join(", ")}.` : "",
    " A ring of 28 bars shows each Legend day's gain or loss.",
  ].join("");
}

// Each Legend Persona's emblem in a 64 by 64 box: shapes filled in dark
// ink, thick dark lines, and thin lines cut back in the disk's orange.
const EMBLEMS: Record<string, { fill?: string[]; line?: string[]; cut?: string[] }> = {
  brick_wall: {
    fill: ["M32 4 L56 12 V30 C56 45 46 55 32 60 C18 55 8 45 8 30 V12 Z"],
    cut: ["M12 24 H52 M12 36 H52 M32 12 V24 M22 24 V36 M42 24 V36 M32 36 V52"],
  },
  offense_machine: { fill: ["M37 4 L12 36 H30 L26 60 L52 26 H34 Z"] },
  glass_cannon: {
    fill: [
      "M24 60 C12 60 8 48 14 38 C18 30 24 24 22 8 C34 18 40 30 38 44 C37 54 32 60 24 60 Z",
      "M45 60 C37 60 35 52 39 45 C42 40 45 36 44 26 C53 34 57 42 55 50 C54 56 50 60 45 60 Z",
    ],
  },
  late_surge: {
    fill: ["M40 12 H58 V30 Z"],
    line: ["M8 54 L26 36 L36 46 L52 18"],
  },
  reset_rusher: { fill: ["M38 6 A27 27 0 1 0 58 44 A21 21 0 1 1 38 6 Z"] },
  iron_grinder: {
    line: ["M10 16 L32 30 L54 16 M10 31 L32 45 L54 31 M10 46 L32 60 L54 46"],
  },
  one_trick: {
    fill: ["M8 46 L11 16 L23 30 L32 10 L41 30 L53 16 L56 46 Z", "M8 51 H56 V58 H8 Z"],
  },
  legend: {
    fill: ["M32 4 L40 24 L60 26 L44 39 L50 60 L32 48 L14 60 L20 39 L4 26 L24 24 Z"],
  },
};

const SCORE = '"Big Shoulders Display", Archivo, sans-serif';
const BODY = "Archivo, system-ui, sans-serif";
const INK = "#fff4e6";
const SOFT = "#e9d6c2";
const GOLD = "#ffd447";
const ORANGE = "#ff8a1f";
const EMBER = "#e0412f";
const NIGHT = "#140904";

type Context = CanvasRenderingContext2D;

function font(
  context: Context,
  weight: number,
  size: number,
  family: string,
  spacing = 0,
) {
  context.font = `${weight} ${size}px ${family}`;
  // Letter spacing is newer than the rest; older browsers draw without it.
  (context as Context & { letterSpacing?: string }).letterSpacing = `${spacing}px`;
}

/** Shrinks the font until `text` fits `width`; returns the size used. */
function fit(
  context: Context,
  text: string,
  width: number,
  size: number,
  weight: number,
  family: string,
  spacing = 0,
): number {
  let current = size;
  font(context, weight, current, family, spacing);
  while (context.measureText(text).width > width && current > 18) {
    current -= 2;
    font(context, weight, current, family, spacing);
  }
  return current;
}

/** Lines of `text` no wider than `width` at the context's font. */
function wrapLines(context: Context, text: string, width: number): string[] {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(/\s+/)) {
    const next = line ? `${line} ${word}` : word;
    if (line && context.measureText(next).width > width) {
      lines.push(line);
      line = word;
    } else line = next;
  }
  if (line) lines.push(line);
  return lines;
}

function pill(context: Context, x: number, y: number, width: number, height: number) {
  context.beginPath();
  context.roundRect(x, y, width, height, height / 2);
}

function emblem(context: Context, key: string, x: number, y: number, radius: number) {
  const disk = context.createRadialGradient(
    x - radius / 3,
    y - radius / 3,
    4,
    x,
    y,
    radius,
  );
  disk.addColorStop(0, "#ffc46b");
  disk.addColorStop(1, "#ff6a1a");
  context.save();
  context.shadowColor = "rgb(255 120 30 / 0.7)";
  context.shadowBlur = 40;
  context.fillStyle = disk;
  context.beginPath();
  context.arc(x, y, radius, 0, Math.PI * 2);
  context.fill();
  context.restore();
  const shape = EMBLEMS[key] ?? EMBLEMS.legend!;
  const scale = (radius * 1.15) / 64;
  context.save();
  context.translate(x - 32 * scale, y - 32 * scale);
  context.scale(scale, scale);
  context.fillStyle = NIGHT;
  for (const path of shape.fill ?? []) context.fill(new Path2D(path));
  context.lineCap = "round";
  context.lineJoin = "round";
  context.strokeStyle = NIGHT;
  context.lineWidth = 6;
  for (const path of shape.line ?? []) context.stroke(new Path2D(path));
  context.strokeStyle = "#ff8a2a";
  context.lineWidth = 3.5;
  for (const path of shape.cut ?? []) context.stroke(new Path2D(path));
  context.restore();
}

function sparkle(context: Context, x: number, y: number, size: number) {
  context.beginPath();
  context.moveTo(x, y - size);
  context.quadraticCurveTo(x, y, x + size, y);
  context.quadraticCurveTo(x, y, x, y + size);
  context.quadraticCurveTo(x, y, x - size, y);
  context.quadraticCurveTo(x, y, x, y - size);
  context.fill();
}

/**
 * The fingerprint: one bar a Legend day around a ring, from Day 1 at the
 * top clockwise, gains rising out in gold and losses sinking in in ember.
 * The best day carries a bright tip and each +320 day a sparkle.
 */
function fingerprint(context: Context, facts: PosterFacts, cx: number, cy: number) {
  const base = 232;
  const out = 92;
  const inward = 52;
  const most = Math.max(1, ...facts.days.map((day) => Math.abs(day.net ?? 0)));
  context.save();
  context.strokeStyle = "rgb(255 200 140 / 0.2)";
  context.lineWidth = 2;
  context.beginPath();
  context.arc(cx, cy, base, 0, Math.PI * 2);
  context.stroke();
  facts.days.forEach((day, index) => {
    const angle = -Math.PI / 2 + ((index + 0.5) * Math.PI * 2) / facts.days.length;
    const point = (radius: number) =>
      [cx + Math.cos(angle) * radius, cy + Math.sin(angle) * radius] as const;
    if (day.state !== "played" || day.net === null) {
      const [x, y] = point(base);
      context.fillStyle =
        day.state === "missing" ? "transparent" : "rgb(255 244 230 / 0.32)";
      context.strokeStyle = "rgb(255 244 230 / 0.4)";
      context.lineWidth = 2;
      context.beginPath();
      context.arc(x, y, 5, 0, Math.PI * 2);
      context.fill();
      context.stroke();
      return;
    }
    const length = Math.max(
      6,
      (Math.abs(day.net) / most) * (day.net >= 0 ? out : inward),
    );
    const from = point(day.net >= 0 ? base + 8 : base - 8);
    const to = point(day.net >= 0 ? base + 8 + length : base - 8 - length);
    const paint = context.createLinearGradient(from[0], from[1], to[0], to[1]);
    if (day.net >= 0) {
      paint.addColorStop(0, GOLD);
      paint.addColorStop(1, ORANGE);
    } else {
      paint.addColorStop(0, "#ff6a4d");
      paint.addColorStop(1, EMBER);
    }
    context.save();
    context.shadowColor =
      day.net >= 0 ? "rgb(255 170 60 / 0.75)" : "rgb(224 65 47 / 0.7)";
    context.shadowBlur = 18;
    context.strokeStyle = paint;
    context.lineCap = "round";
    context.lineWidth = 15;
    context.beginPath();
    context.moveTo(...from);
    context.lineTo(...to);
    context.stroke();
    context.restore();
    if (day.best) {
      context.save();
      context.shadowColor = "rgb(255 236 180 / 1)";
      context.shadowBlur = 30;
      context.fillStyle = "#fff6d8";
      context.beginPath();
      context.arc(to[0], to[1], 11, 0, Math.PI * 2);
      context.fill();
      context.restore();
    }
    if (day.perfect) {
      const [x, y] = point(base + 8 + length + 26);
      context.save();
      context.shadowColor = "rgb(255 240 170 / 0.9)";
      context.shadowBlur = 16;
      context.fillStyle = "#fff3b0";
      sparkle(context, x, y, 13);
      context.restore();
    }
  });
  context.restore();
}

/** Draws the poster for `facts` on a fresh canvas. */
export async function drawPoster(facts: PosterFacts): Promise<HTMLCanvasElement> {
  await Promise.all([
    document.fonts.load(`800 100px "Big Shoulders Display"`),
    document.fonts.load(`600 32px Archivo`),
  ]).catch(() => undefined);
  const { width, height } = POSTER;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("no canvas");
  const pad = 80;
  const ring = { x: width / 2, y: 880 };

  // Obsidian lit from within by the ring, with contour lines around it.
  context.fillStyle = "#0b0604";
  context.fillRect(0, 0, width, height);
  for (const [x, y, radius, colour] of [
    [ring.x, ring.y, 720, "rgb(255 110 20 / 0.30)"],
    [width - 120, 80, 560, "rgb(255 212 71 / 0.12)"],
    [60, height - 60, 640, "rgb(179 38 30 / 0.26)"],
  ] as const) {
    const glow = context.createRadialGradient(x, y, 0, x, y, radius);
    glow.addColorStop(0, colour);
    glow.addColorStop(1, "rgb(0 0 0 / 0)");
    context.fillStyle = glow;
    context.fillRect(0, 0, width, height);
  }
  context.lineWidth = 1.5;
  for (let radius = 360, step = 0; radius < 900; radius += 38, step++) {
    context.strokeStyle = `rgb(255 190 120 / ${Math.max(0.015, 0.09 - step * 0.006)})`;
    context.beginPath();
    context.arc(ring.x, ring.y, radius, 0, Math.PI * 2);
    context.stroke();
  }
  const band = context.createLinearGradient(0, 0, width, 0);
  band.addColorStop(0, GOLD);
  band.addColorStop(1, ORANGE);
  context.fillStyle = band;
  context.fillRect(0, 0, width, 10);

  // Masthead: the brand, and the Season as a badge.
  context.textBaseline = "alphabetic";
  context.fillStyle = band;
  font(context, 800, 46, SCORE, 6);
  context.fillText("CLASH LENS", pad, 104);
  font(context, 700, 24, BODY, 3);
  const badgeWidth = context.measureText(facts.badge).width + 48;
  context.strokeStyle = ORANGE;
  context.lineWidth = 2.5;
  pill(context, width - pad - badgeWidth, 66, badgeWidth, 52);
  context.stroke();
  context.fillStyle = GOLD;
  context.fillText(facts.badge, width - pad - badgeWidth + 24, 101);

  // The Clasher.
  context.fillStyle = INK;
  fit(context, facts.name, width - pad * 2, 150, 800, SCORE);
  context.fillText(facts.name, pad, 262);
  if (facts.clan) {
    font(context, 600, 26, BODY);
    const clanWidth = Math.min(
      width - pad * 2,
      context.measureText(facts.clan).width + 44,
    );
    context.strokeStyle = "rgb(255 244 230 / 0.4)";
    context.lineWidth = 2;
    pill(context, pad, 286, clanWidth, 46);
    context.stroke();
    context.fillStyle = SOFT;
    context.fillText(facts.clan, pad + 22, 318, clanWidth - 44);
  }

  // The Legend Persona: emblem, name and the numbers that earned it.
  emblem(context, facts.persona.key, pad + 58, 440, 58);
  const text = pad + 150;
  context.fillStyle = "#ffb067";
  fit(context, facts.persona.name.toUpperCase(), width - text - pad, 68, 800, SCORE, 1);
  context.fillText(facts.persona.name.toUpperCase(), text, 434);
  font(context, 500, 27, BODY);
  context.fillStyle = SOFT;
  wrapLines(context, facts.persona.reason, width - text - pad)
    .slice(0, 2)
    .forEach((line, index) => context.fillText(line, text, 478 + index * 36));

  // The fingerprint, with the finish at its heart.
  fingerprint(context, facts, ring.x, ring.y);
  context.textAlign = "center";
  const rank = context.createLinearGradient(0, ring.y - 90, 0, ring.y);
  rank.addColorStop(0, "#fff6dc");
  rank.addColorStop(1, "#ffb347");
  context.fillStyle = rank;
  fit(context, facts.rank, 290, 118, 800, SCORE);
  context.fillText(facts.rank, ring.x, ring.y + 4);
  font(context, 700, 21, BODY, 5);
  context.fillStyle = "#f0cfa8";
  context.fillText("OFFICIAL RANK", ring.x, ring.y + 44);
  if (facts.trophies) {
    font(context, 700, 34, SCORE, 1);
    context.fillStyle = INK;
    context.fillText(`${facts.trophies} TROPHIES`, ring.x, ring.y + 90);
  }

  // How far up the Season's players that put them.
  if (facts.top) {
    font(context, 800, 28, BODY, 3);
    const topWidth = context.measureText(facts.top).width + 64;
    const glow = context.createLinearGradient(
      ring.x - topWidth / 2,
      0,
      ring.x + topWidth / 2,
      0,
    );
    glow.addColorStop(0, GOLD);
    glow.addColorStop(1, ORANGE);
    context.save();
    context.shadowColor = "rgb(255 150 40 / 0.8)";
    context.shadowBlur = 34;
    context.fillStyle = glow;
    pill(context, ring.x - topWidth / 2, 1226, topWidth, 60);
    context.fill();
    context.restore();
    context.fillStyle = NIGHT;
    context.fillText(facts.top, ring.x, 1266);
  }

  // One ribbon of highlights, then the brand and the tag.
  if (facts.ribbon.length) {
    context.strokeStyle = "rgb(255 190 120 / 0.28)";
    context.lineWidth = 1.5;
    for (const y of [1312, 1376]) {
      context.beginPath();
      context.moveTo(pad, y);
      context.lineTo(width - pad, y);
      context.stroke();
    }
    const line = facts.ribbon.join("   ·   ").toUpperCase();
    context.fillStyle = INK;
    fit(context, line, width - pad * 2, 30, 700, SCORE, 2);
    context.fillText(line, ring.x, 1355);
  }
  context.textAlign = "left";
  font(context, 600, 24, BODY, 1);
  context.fillStyle = SOFT;
  context.fillText("clashlens.net", pad, 1418);
  context.textAlign = "right";
  context.fillText(facts.tag, width - pad, 1418);
  return canvas;
}

export function posterBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) =>
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("empty"))),
      "image/png",
    ),
  );
}
