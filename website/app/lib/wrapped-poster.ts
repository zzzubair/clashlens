import {
  knownStars,
  percent,
  signed,
  type Wrapped,
  type WrappedDayState,
  type WrappedStory,
} from "./wrapped";
import { paintLand } from "./land";

export const POSTER = { width: 1080, height: 1440 };

export interface PosterFacts {
  name: string;
  clan: string | null;
  tag: string;
  badge: string;
  persona: { key: string; name: string; reason: string };
  rank: string;
  trophies: string | null;
  top: string | null;
  partial: boolean;
  ribbon: string[];
  days: { state: WrappedDayState; net: number | null; best: boolean; perfect: boolean }[];
}

const counted = (value: number) => value.toLocaleString("en-US");

export function posterFacts(wrapped: Wrapped, story: WrappedStory): PosterFacts {
  const { season, league, armies, persona } = story;
  const middle = new Date(Date.parse(season.seasonStart) + 14 * 86_400_000);
  const month = middle.toLocaleString("en-US", { month: "short", timeZone: "UTC" });
  const beats = league.finalTrophies?.beatsPercent;
  const top = beats == null ? null : Math.max(1, 100 - beats);
  const army = armies?.offense[0];
  const best = season.rhythm.bestDay;
  const perfect = new Set(season.rhythm.perfectDays);
  const ribbon = [
    league.offense?.yours == null
      ? null
      : `${percent(league.offense.yours)} 3★ of ${counted(knownStars(season.attackStars))}`,
    league.defense?.yours == null
      ? null
      : `−${league.defense.yours.toFixed(1)} a defense`,
    best && best.netChange > 0 ? `${signed(best.netChange)} best day` : null,
    army?.name ?? null,
  ].filter((item): item is string => item !== null);
  return {
    name: wrapped.name ?? wrapped.tag,
    clan: wrapped.clan,
    tag: wrapped.tag,
    badge: `${month} ${middle.getUTCFullYear()} Wrapped`,
    persona,
    rank: `#${counted(season.officialFinalRank)}`,
    trophies: season.finalTrophies === null ? null : counted(season.finalTrophies),
    top: top !== null && top <= 50 ? `Top ${top}% of players` : null,
    partial: season.rhythm.partial,
    ribbon:
      season.rhythm.partial && ribbon[0]
        ? [`Recorded: ${ribbon[0]}`, ...ribbon.slice(1)]
        : ribbon,
    days: season.days.map((day) => ({
      state: day.state,
      net: day.netChange,
      best: best?.day === day.day,
      perfect: perfect.has(day.day),
    })),
  };
}

export function posterDescription(facts: PosterFacts): string {
  return [
    `Season Wrapped poster for ${facts.name}: ${facts.persona.name}.`,
    ` Official final rank ${facts.rank}`,
    facts.trophies ? ` on ${facts.trophies} trophies.` : ".",
    facts.top ? ` ${facts.top}.` : "",
    facts.ribbon.length ? ` ${facts.ribbon.join(", ")}.` : "",
    ` The setting sun's 28 rays show each Legend day's gain or loss${facts.partial ? ", where it was recorded" : ""}.`,
  ].join("");
}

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

const TITLE = 'Tomorrow, "Reddit Sans", sans-serif';
const NUMBER = 'Saira, "Reddit Sans", sans-serif';
const BODY = '"Reddit Sans", system-ui, sans-serif';
const INK = "#fff1d6";
const SOFT = "#dcc09a";
const GOLD = "#ffca4f";
const SHEET = "#2a1712";
const LINE = "#4d2d21";
const EDGE = "#0c0504";
const LIP = "#190b08";
const POST = "#8a3f24";
const DARK = "#1a1206";
const LOSS = "#8a1414";

const PIXEL = 5;
const SUN = { x: POSTER.width / 2, y: 740, radius: 325 };
const HORIZON = 930;

type Context = CanvasRenderingContext2D;

function font(
  context: Context,
  weight: number,
  size: number,
  family: string,
  spacing = 0,
) {
  context.font = `${weight} ${size}px ${family}`;
  (context as Context & { letterSpacing?: string }).letterSpacing = `${spacing}px`;
}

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

function write(context: Context, text: string, x: number, y: number, width: number) {
  let shown = text;
  while (context.measureText(shown).width > width && shown.length > 1)
    shown = `${Array.from(shown.replace(/…$/, "")).slice(0, -1).join("")}…`;
  context.fillText(shown, x, y);
}

function plate(context: Context, x: number, y: number, width: number, height: number) {
  context.fillStyle = EDGE;
  context.fillRect(x - PIXEL, y, width + 2 * PIXEL, height);
  context.fillRect(x, y - PIXEL, width, height + 2 * PIXEL);
  const gold = context.createLinearGradient(0, y, 0, y + height);
  gold.addColorStop(0, "#ffd447");
  gold.addColorStop(1, "#ff8a1f");
  context.fillStyle = gold;
  context.fillRect(x, y, width, height);
  context.fillStyle = "#c75f0a";
  context.fillRect(x, y + height - PIXEL, width, PIXEL);
}

function emblem(context: Context, key: string, x: number, y: number, size: number) {
  plate(context, x, y, size, size);
  const shape = EMBLEMS[key] ?? EMBLEMS.legend!;
  const scale = (size * 0.66) / 64;
  context.save();
  context.translate(x + size * 0.17, y + size * 0.15);
  context.scale(scale, scale);
  context.fillStyle = DARK;
  for (const path of shape.fill ?? []) context.fill(new Path2D(path));
  context.strokeStyle = DARK;
  context.lineWidth = 7;
  for (const path of shape.line ?? []) context.stroke(new Path2D(path));
  context.strokeStyle = "#ffae33";
  context.lineWidth = 3.5;
  for (const path of shape.cut ?? []) context.stroke(new Path2D(path));
  context.restore();
}

function rays(context: Context, facts: PosterFacts) {
  const base = SUN.radius + 20;
  const reach = { out: 85, in: 75 };
  const most = Math.max(1, ...facts.days.map((day) => Math.abs(day.net ?? 0)));
  const block = (radius: number, angle: number, size: number, colour: string) => {
    const snap = (at: number) => Math.round(at / PIXEL) * PIXEL;
    context.fillStyle = colour;
    context.fillRect(
      snap(SUN.x + Math.cos(angle) * radius - size / 2),
      snap(SUN.y + Math.sin(angle) * radius - size / 2),
      size,
      size,
    );
  };
  facts.days.forEach((day, index) => {
    const angle = -Math.PI + ((index + 0.5) * Math.PI) / facts.days.length;
    if (day.state !== "played" || day.net === null) {
      block(base, angle, 2 * PIXEL, day.state === "missing" ? "#7a4a55" : SOFT);
      return;
    }
    const gain = day.net >= 0;
    const length = Math.max(
      2 * PIXEL,
      (Math.abs(day.net) / most) * (gain ? reach.out : reach.in),
    );
    for (let step = 0; step <= length; step += PIXEL / 2) {
      const radius = gain ? base + step : SUN.radius - 6 - step;
      block(
        radius,
        angle,
        3 * PIXEL,
        gain ? (step < length / 2 ? "#ff8a1f" : GOLD) : LOSS,
      );
    }
    if (day.best) block(base + length, angle, 4 * PIXEL, "#fff6d8");
    if (day.perfect) {
      const spark = base + length + 6 * PIXEL;
      block(spark, angle, 2 * PIXEL, "#fff6d8");
    }
  });
}

function board(context: Context, x: number, y: number, width: number, height: number) {
  for (const post of [x + width * 0.12, x + width * 0.88 - 40]) {
    context.fillStyle = EDGE;
    context.fillRect(post, y + height, 40, 45);
    context.fillStyle = POST;
    context.fillRect(post + PIXEL, y + height, 30, 40);
  }
  context.fillStyle = EDGE;
  context.fillRect(x - PIXEL, y, width + 2 * PIXEL, height + PIXEL);
  context.fillRect(x, y + height, width, 3 * PIXEL);
  context.fillStyle = LIP;
  context.fillRect(x, y + height + PIXEL, width, PIXEL);
  context.fillStyle = SHEET;
  context.fillRect(x, y, width, height);
  const roof = { x: x - 20, y: y - 30, width: width + 40, height: 35 };
  context.fillStyle = EDGE;
  context.fillRect(roof.x + 10, roof.y - PIXEL, roof.width - 20, PIXEL);
  context.fillRect(roof.x - PIXEL, roof.y + 10, roof.width + 2 * PIXEL, roof.height - 5);
  context.fillRect(roof.x, roof.y, roof.width, roof.height);
  for (let tile = 0; tile < roof.width - 10; tile += 30) {
    const left = roof.x + PIXEL + tile;
    const wide = Math.min(25, roof.x + roof.width - PIXEL - left);
    context.fillStyle = "#c7403d";
    context.fillRect(left, roof.y + PIXEL, wide, 25);
    context.fillStyle = "#ff8f49";
    context.fillRect(left, roof.y + PIXEL, wide, PIXEL);
  }
}

function land(context: Context) {
  const small = document.createElement("canvas");
  const scale = 2 / PIXEL;
  paintLand(small, {
    night: true,
    width: POSTER.width * scale,
    height: POSTER.height * scale,
    horizon: HORIZON * scale,
    soil: POSTER.height * scale,
    sun: SUN.x * scale,
    sunLift: 95 * scale,
    clearSun: true,
    plots: [70, 780].map((x) => ({
      x: x * scale,
      y: 1375 * scale,
      w: 230 * scale,
      h: 60 * scale,
      open: true,
    })),
  });
  context.imageSmoothingEnabled = false;
  context.drawImage(small, 0, 0, POSTER.width, POSTER.height);
}

export async function drawPoster(facts: PosterFacts): Promise<HTMLCanvasElement> {
  await Promise.all([
    document.fonts.load("800 100px Tomorrow"),
    document.fonts.load("800 100px Saira"),
    document.fonts.load('600 32px "Reddit Sans"'),
  ]).catch(() => undefined);
  const { width, height } = POSTER;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("no canvas");
  const pad = 70;
  const inner = width - pad * 2;
  land(context);
  rays(context, facts);

  context.textBaseline = "alphabetic";
  context.fillStyle = INK;
  font(context, 800, 38, TITLE);
  context.fillText("Clash Lens", pad, 100);
  context.textAlign = "right";
  context.fillStyle = GOLD;
  font(context, 700, 34, TITLE);
  context.fillText(facts.badge, width - pad, 100);
  context.textAlign = "center";
  context.fillStyle = INK;
  fit(context, facts.name, inner, 104, 800, TITLE);
  write(context, facts.name, SUN.x, 214, inner);
  if (facts.clan) {
    font(context, 600, 32, BODY);
    context.fillStyle = SOFT;
    write(context, facts.clan, SUN.x, 266, inner);
  }

  context.fillStyle = DARK;
  font(context, 700, 32, BODY);
  context.fillText("Official rank", SUN.x, 530);
  fit(context, facts.rank, 440, 150, 800, NUMBER, -3);
  context.fillText(facts.rank, SUN.x, 645);
  if (facts.trophies) {
    font(context, 700, 38, NUMBER);
    context.fillText(`${facts.trophies} trophies`, SUN.x, 698);
  }

  const sign = { x: pad, y: 1010, width: inner, height: 316 };
  board(context, sign.x, sign.y, sign.width, sign.height);
  emblem(context, facts.persona.key, sign.x + 36, sign.y + 40, 130);
  context.textAlign = "left";
  const text = sign.x + 202;
  const room = sign.x + sign.width - text - 36;
  context.fillStyle = GOLD;
  fit(context, facts.persona.name, room, 66, 800, TITLE);
  context.fillText(facts.persona.name, text, sign.y + 92);
  font(context, 600, 31, BODY);
  context.fillStyle = INK;
  wrapLines(context, facts.persona.reason, room)
    .slice(0, 2)
    .forEach((line, index) => context.fillText(line, text, sign.y + 140 + index * 40));
  if (facts.ribbon.length) {
    context.fillStyle = LINE;
    context.fillRect(sign.x + 36, sign.y + 222, sign.width - 72, PIXEL);
    const line = facts.ribbon.join("   ·   ");
    context.textAlign = "center";
    context.fillStyle = INK;
    fit(context, line, sign.width - 72, 34, 700, NUMBER);
    context.fillText(line, SUN.x, sign.y + 278);
  }

  if (facts.top) {
    font(context, 800, 34, TITLE);
    const topWidth = Math.ceil((context.measureText(facts.top).width + 60) / 10) * 10;
    plate(context, SUN.x - topWidth / 2, 880, topWidth, 65);
    context.textAlign = "center";
    context.fillStyle = DARK;
    context.fillText(facts.top, SUN.x, 923);
  }

  context.fillStyle = INK;
  font(context, 700, 30, BODY);
  context.textAlign = "left";
  context.fillText("clashlens.net", pad, 1412);
  context.textAlign = "right";
  context.fillText(facts.tag, width - pad, 1412);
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
